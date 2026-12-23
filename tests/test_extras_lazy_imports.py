"""Importar el producto no debe iniciar backends opcionales pesados."""

import json
import os
import subprocess
import sys
from pathlib import Path


def test_core_and_extraction_imports_are_lazy_in_fresh_process():
    root = Path(__file__).resolve().parents[1]
    env = {**os.environ, "PYTHONPATH": str(root)}
    probe = subprocess.run(
        [
            sys.executable,
            "-c",
            "import nexo, nexo.file_extraction, nexo.extras.document_conversion; "
            "import json,sys; print(json.dumps(sorted(sys.modules)))",
        ],
        cwd=root,
        env=env,
        check=True,
        capture_output=True,
        text=True,
        timeout=30,
    )
    modules = json.loads(probe.stdout)
    heavy = {
        "torch",
        "transformers",
        "sentence_transformers",
        "pytesseract",
        "numpy",
        "pandas",
        "pyarrow",
        "h5py",
        "netCDF4",
        "rasterio",
        "av",
        "olefile",
        "openpyxl",
    }
    assert not heavy.intersection(module.split(".")[0] for module in modules)
