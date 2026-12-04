import type { Detection } from "./browserDetection";

export type ModelBase = "mobilenet_v2" | "lite_mobilenet_v2";
// COCO class names by the model output index (index i = COCO id i + 1; "" = unused id)
const CLASSES = [
  "person", "bicycle", "car", "motorcycle", "airplane", "bus", "train", "truck", "boat", "traffic light",
  "fire hydrant", "", "stop sign", "parking meter", "bench", "bird", "cat", "dog", "horse", "sheep", "cow",
  "elephant", "bear", "zebra", "giraffe", "", "backpack", "umbrella", "", "", "handbag", "tie", "suitcase",
  "frisbee", "skis", "snowboard", "sports ball", "kite", "baseball bat", "baseball glove", "skateboard",
  "surfboard", "tennis racket", "bottle", "", "wine glass", "cup", "fork", "knife", "spoon", "bowl",
  "banana", "apple", "sandwich", "orange", "broccoli", "carrot", "hot dog", "pizza", "donut", "cake",
  "chair", "couch", "potted plant", "bed", "", "dining table", "", "", "toilet", "", "tv", "laptop", "mouse",
  "remote", "keyboard", "cell phone", "microwave", "oven", "toaster", "sink", "refrigerator", "", "book",
  "clock", "vase", "scissors", "teddy bear", "hair drier", "toothbrush"];

export interface Detector {
  detect(frame: HTMLCanvasElement): Promise<Detection[]>;
  /** "webgl" (graphics card, fast) or "cpu" (slow: about one picture a second) */
  backend: string;
}

/** COCO-SSD, as `model.detect(frame, 30, 0.2)` gives it, but the results are read with
 *  `await data()` instead of `dataSync()`, which would freeze the page while the graphics card
 *  works. The model files are downloaded from Google's servers the first time.
 *  mobilenet_v2: ~27 ms a picture on an M1 Pro (up to ~35 fps). lite_mobilenet_v2: ~18 ms (up to
 *  ~60 fps) but finds about 12% fewer people (measured on the demo clip). */
export async function loadCocoSsd(base: ModelBase = "mobilenet_v2"): Promise<Detector> {
  const tf = await import("@tensorflow/tfjs");
  // graphics card when the browser offers it (Chrome, Edge, Safari, Firefox), otherwise the CPU
  try { if (!(await tf.setBackend("webgl"))) await tf.setBackend("cpu"); }
  catch { await tf.setBackend("cpu"); }
  await tf.ready();
  const cocoSsd = await import("@tensorflow-models/coco-ssd");
  const model = await cocoSsd.load({ base });
  const graph = (model as unknown as { model: import("@tensorflow/tfjs").GraphModel }).model;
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
                 class: CLASSES[classes[i]] || `object ${classes[i] + 1}`, score: maxScores[i] };
      });
    },
  };
}
