#!/usr/bin/env python3
"""Quantize multilingual-e5-small to int8 for the corpus's multilingual index.

Dynamic int8 quantization, per channel, with reduce_range: x86 CPUs without
VNNI can saturate full-range int8 products, and reduce_range avoids that at
no measurable cost on ARM. Measured on 3,531 passages in 11 languages
(evaluations/efficiency/results/2026-12-21-embeddings): about 1% lower MRR
than fp32, 28% faster indexing and about 320 MiB less memory.

The output is deterministic for pinned onnx and onnxruntime versions, and was
byte-identical on AMD64 and ARM64, so --expect pins its SHA-256.

    python scripts/quantize_e5.py SOURCE.onnx OUTPUT.onnx [--expect SHA256]

Needs the onnx package (Apache-2.0) as well as onnxruntime; the image installs
it in a temporary directory for this step only.
"""

from __future__ import annotations

import argparse
import hashlib
import sys
import tempfile
from pathlib import Path


def quantize(source: Path, output: Path) -> str:
    from onnxruntime.quantization import QuantType, quantize_dynamic
    from onnxruntime.quantization.shape_inference import quant_pre_process

    with tempfile.TemporaryDirectory() as tmp:
        prepared = Path(tmp) / "prepared.onnx"
        quant_pre_process(str(source), str(prepared), skip_symbolic_shape=True)
        quantize_dynamic(str(prepared), str(output), weight_type=QuantType.QInt8,
                         per_channel=True, reduce_range=True)
    return hashlib.sha256(output.read_bytes()).hexdigest()


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("source", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--expect", default="", help="required SHA-256 of the output")
    args = parser.parse_args(argv)
    digest = quantize(args.source, args.output)
    if args.expect and digest != args.expect:
        args.output.unlink(missing_ok=True)
        print(f"quantized model hash {digest} differs from the pinned {args.expect}",
              file=sys.stderr)
        return 1
    print(f"{args.output}: {digest}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
