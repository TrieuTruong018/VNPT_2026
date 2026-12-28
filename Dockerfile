FROM python:3.12-slim

WORKDIR /harness

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    HOME=/work \
    PYTHONPATH=/harness \
    LITELLM_LOCAL_MODEL_COST_MAP=True \
    TRACK2_ROUND2_SURVIVE_ERRORS=1

COPY requirements.txt /harness/requirements.txt
RUN pip install --no-cache-dir --upgrade pip \
    && pip install --no-cache-dir -r /harness/requirements.txt

COPY track2_harness /harness/track2_harness
COPY submission.json /harness/submission.json

RUN python -m compileall -q /harness/track2_harness \
    && chmod -R a+rX /harness
