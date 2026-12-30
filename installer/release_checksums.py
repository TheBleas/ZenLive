"""Dağıtım dosyaları için deterministik SHA-256 doğrulama özeti oluşturucu."""

from __future__ import annotations

import argparse
import hashlib
from collections.abc import Sequence
from pathlib import Path

_CHUNK_SIZE = 64 * 1024


def compute_sha256(path: Path) -> str:
    """Verilen dosyanın SHA-256 özetini küçük harf hex olarak döner."""
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        while True:
            chunk = fh.read(_CHUNK_SIZE)
            if not chunk:
                break
            digest.update(chunk)
    return digest.hexdigest()


def write_sha256_manifest(files: Sequence[Path], output_path: Path) -> Path:
    """Dosyalar için `<sha256>  <dosya_adi>` biçiminde manifest yazar."""
    resolved = [Path(p) for p in files]
    if not resolved:
        raise ValueError("En az bir dosya yolu verilmelidir.")
    for item in resolved:
        if not item.is_file():
            raise FileNotFoundError(f"Dosya bulunamadı: {item}")

    entries = sorted(
        ((item.name, compute_sha256(item)) for item in resolved),
        key=lambda pair: pair[0].lower(),
    )
    output_path.parent.mkdir(parents=True, exist_ok=True)
    lines = [f"{sha}  {name}" for name, sha in entries]
    output_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return output_path


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="ZenLive SHA256SUMS.txt oluşturucu")
    parser.add_argument("files", nargs="+", help="Özeti alınacak dosya yolları")
    parser.add_argument(
        "--output",
        default="",
        help="Çıktı dosyası (varsayılan: ilk dosyanın klasöründe SHA256SUMS.txt)",
    )
    ns = parser.parse_args(argv)
    targets = [Path(f) for f in ns.files]
    out = Path(ns.output) if ns.output else targets[0].parent / "SHA256SUMS.txt"
    written = write_sha256_manifest(targets, out)
    print(written)
    for line in written.read_text(encoding="utf-8").splitlines():
        print(line)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
