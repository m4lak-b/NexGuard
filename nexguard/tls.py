"""HTTPS: where the server listens, and the self-signed certificate for this computer's names and addresses."""
from __future__ import annotations

import os
from datetime import datetime, timedelta, timezone
from pathlib import Path


# ======================================================================== https
LOOPBACK = {"127.0.0.1", "localhost", "::1"}


def network_addresses() -> list[str]:
    """This computer's IPv4 addresses on the local network (for phones and other computers)."""
    import socket
    found = []
    try:                                       # the address used to reach the network (no packet is sent)
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
            sock.connect(("10.255.255.255", 1))
            found.append(sock.getsockname()[0])
    except OSError:
        pass
    try:
        found += socket.gethostbyname_ex(socket.gethostname())[2]
    except OSError:
        pass
    return [ip for i, ip in enumerate(found) if ip not in found[:i] and not ip.startswith("127.")]


def ensure_cert(data_dir: Path, ips: list[str] | None = None) -> tuple[str, str]:
    """A self-signed certificate for localhost, this computer's name and its network addresses.
    Made again when an address is missing (the computer joined another network) or it expires soon."""
    import ipaddress
    import socket
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import rsa
    from cryptography.x509.oid import NameOID

    tls = Path(data_dir) / "tls"
    tls.mkdir(parents=True, exist_ok=True)
    key_p, cert_p = tls / "key.pem", tls / "cert.pem"
    host = socket.gethostname().split(".")[0] or "nexguard"
    names = sorted({"localhost", host, f"{host}.local"})
    want_ips = sorted({"127.0.0.1", *(ips or [])})
    if cert_p.exists():
        try:
            old = x509.load_pem_x509_certificate(cert_p.read_bytes())
            san = old.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
            have = {str(i) for i in san.get_values_for_type(x509.IPAddress)} | set(san.get_values_for_type(x509.DNSName))
            fresh = old.not_valid_after_utc - datetime.now(timezone.utc) > timedelta(days=30)
            if fresh and set(want_ips) <= have and set(names) <= have:
                return str(key_p), str(cert_p)
        except (ValueError, x509.ExtensionNotFound):
            pass
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, f"NexGuard ({host})")])
    alt = [x509.DNSName(n) for n in names] + [x509.IPAddress(ipaddress.ip_address(i)) for i in want_ips]
    cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name)
            .public_key(key.public_key()).serial_number(x509.random_serial_number())
            .not_valid_before(datetime.now(timezone.utc) - timedelta(days=1))
            .not_valid_after(datetime.now(timezone.utc) + timedelta(days=397))
            .add_extension(x509.SubjectAlternativeName(alt), False)
            .add_extension(x509.BasicConstraints(ca=False, path_length=None), True)
            .add_extension(x509.ExtendedKeyUsage([x509.oid.ExtendedKeyUsageOID.SERVER_AUTH]), False)
            .sign(key, hashes.SHA256()))
    key_p.write_bytes(key.private_bytes(serialization.Encoding.PEM,
                                        serialization.PrivateFormat.TraditionalOpenSSL,
                                        serialization.NoEncryption()))
    try:
        os.chmod(key_p, 0o600)
    except OSError:
        pass
    cert_p.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    return str(key_p), str(cert_p)


def listeners(host: str, port: int | None, https: bool, network: bool, allow_http: bool,
              network_port: int = 8443) -> list[dict]:
    """Where the dashboard listens. On this computer alone (localhost) plain HTTP is safe: the traffic
    never leaves the computer. As soon as other devices can reach it, it is HTTPS (unless forced)."""
    if network:                                # this computer (HTTP) + phones and other computers (HTTPS)
        return [{"host": "127.0.0.1", "port": port or 8888, "tls": False},
                {"host": "0.0.0.0", "port": network_port, "tls": True}]
    tls = https or (host not in LOOPBACK and not allow_http)
    return [{"host": host, "port": port or (8443 if tls else 8888), "tls": tls}]
