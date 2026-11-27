import type { Detection } from "./browserDetection";

export interface Detector {
  detect(frame: HTMLCanvasElement): Promise<Detection[]>;
  /** "webgl" (graphics card, fast) or "cpu" (slow: about one picture a second) */
  backend: string;
}

/** COCO-SSD (mobilenet_v2), as `model.detect(frame, 30, 0.2)` gives it, but the results are read
 *  with `await data()` instead of `dataSync()`, which would freeze the page while the graphics
 *  card works. The model files are downloaded from Google's servers the first time. */
export async function loadCocoSsd(): Promise<Detector> {
  const tf = await import("@tensorflow/tfjs");
  // graphics card when the browser offers it (Chrome, Edge, Safari, Firefox), otherwise the CPU
  try { if (!(await tf.setBackend("webgl"))) await tf.setBackend("cpu"); }
  catch { await tf.setBackend("cpu"); }
  await tf.ready();
  const cocoSsd = await import("@tensorflow-models/coco-ssd");
  const model = await cocoSsd.load({ base: "mobilenet_v2" });
  const graph = (model as unknown as { model: import("@tensorflow/tfjs").GraphModel }).model;
  const CLASS_NAMES: Record<number, string> = { 0: "person", 76: "cell phone" };   // the only classes used
  const maxBoxes = 30, minScore = 0.2;
  return {
    backend: tf.getBackend(),
    detect: async frame => {
      const input = tf.tidy(() => tf.expandDims(tf.browser.fromPixels(frame)));
      const height = input.shape[1]!, width = input.shape[2]!;
      const result = await graph.executeAsync(input) as import("@tensorflow/tfjs").Tensor[];
      input.dispose();
      const [scores, boxes] = await Promise.all([result[0].data(), result[1].data()]);
      const numBoxes = result[0].shape[1]!, numClasses = result[0].shape[2]!;
      tf.dispose(result);
      const maxScores: number[] = new Array(numBoxes), classes: number[] = new Array(numBoxes);
      for (let i = 0; i < numBoxes; i++) {                 // best class of each box
        let max = Number.MIN_VALUE, index = -1;
        for (let j = 0; j < numClasses; j++) { const sc = scores[i * numClasses + j]; if (sc > max) { max = sc; index = j; } }
        maxScores[i] = max; classes[i] = index;
      }
      const boxTensor = tf.tensor2d(boxes as Float32Array, [numBoxes, 4]);
      const kept = await tf.image.nonMaxSuppressionAsync(boxTensor, maxScores, maxBoxes, minScore, minScore);
      const indexes = await kept.data();
      boxTensor.dispose(); kept.dispose();
      return Array.from(indexes, i => {
        const y1 = boxes[i * 4] * height, x1 = boxes[i * 4 + 1] * width, y2 = boxes[i * 4 + 2] * height, x2 = boxes[i * 4 + 3] * width;
        return { bbox: [x1, y1, x2 - x1, y2 - y1] as [number, number, number, number],
                 class: CLASS_NAMES[classes[i]] ?? `class ${classes[i] + 1}`, score: maxScores[i] };
      });
    },
  };
}
