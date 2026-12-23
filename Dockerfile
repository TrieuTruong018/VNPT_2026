# VNPT AI Track 2 — The Builder
# Base image: CUDA 12.2 with Ubuntu 22.04 (native Python 3.10+, required by openai-agents)
FROM nvidia/cuda:12.2.0-devel-ubuntu22.04

ENV DEBIAN_FRONTEND=noninteractive \
    PYTHONUNBUFFERED=1 \
    OPENAI_AGENTS_DISABLE_TRACING=1 \
    HF_HOME=/opt/hf_cache \
    TOKENIZERS_PARALLELISM=false

# System dependencies
RUN apt-get update && apt-get install -y --no-install-recommends \
        python3 \
        python3-pip \
        git \
        ca-certificates \
    && rm -rf /var/lib/apt/lists/* \
    && ln -sf /usr/bin/python3 /usr/bin/python

WORKDIR /code

# Install Python dependencies first for layer caching
COPY requirements.txt requirements-ml.txt /code/
RUN pip3 install --no-cache-dir --upgrade pip \
    && pip3 install --no-cache-dir -r requirements.txt \
    && pip3 install --no-cache-dir -r requirements-ml.txt

# Copy repository source
COPY . /code

# [Member 3 / Member 5] Uncomment at freeze stage to bake HF models & Offline KB into image:
# RUN python -c "from sentence_transformers import SentenceTransformer; SentenceTransformer('AITeamVN/Vietnamese_Embedding_v2')" \
#  && python -c "from transformers import AutoTokenizer, AutoModelForSequenceClassification; AutoTokenizer.from_pretrained('AITeamVN/Vietnamese_Reranker'); AutoModelForSequenceClassification.from_pretrained('AITeamVN/Vietnamese_Reranker')"
# RUN python data_process.py --build

# Enable offline HuggingFace resolution at runtime (uncomment once models are baked above)
# ENV HF_HUB_OFFLINE=1

CMD ["bash", "inference.sh"]
