#!/bin/bash
set -euo pipefail

python data_process.py --check-only
python predict.py --input /code/private_test.json --output-dir /code
