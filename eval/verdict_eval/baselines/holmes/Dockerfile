# HolmesGPT second baseline (ADD-11). Build: `make holmes-image`.
# Holmes runs here, not on the host: its bash toolset could otherwise read any host file,
# including faults/ground_truth/. The container sees only what the adapter mounts.

# python:3.12-slim, multi-arch index digest pulled 2026-12-01 (image created 2026-11-24).
FROM python@sha256:5b5fe805d367f8f5a359ded6ab2652b7f9a206453ee6ee789c0045ba6ec15016

ARG TARGETARCH
# Released 2026-11-30: https://pypi.org/project/holmesgpt/0.49.0/
ARG HOLMES_VERSION=0.49.0
# Same minor as the cluster's API server (v1.36.4, `kubectl version`). Checksums from
# https://dl.k8s.io/release/v1.36.4/bin/linux/<arch>/kubectl.sha256
ARG KUBECTL_VERSION=v1.36.4
ARG KUBECTL_SHA256_arm64=0ecf44450ee6063bf19dd166a103ee6df4a9034455c2abce626e6eea657d73fb
ARG KUBECTL_SHA256_amd64=8b8f088da2dab964f853b38464033b1be15ede2839eca751482357c45abdd05a

RUN apt-get update \
    && apt-get install -y --no-install-recommends curl ca-certificates jq git \
    && rm -rf /var/lib/apt/lists/*

RUN set -eu; \
    case "$TARGETARCH" in arm64) sum="$KUBECTL_SHA256_arm64";; amd64) sum="$KUBECTL_SHA256_amd64";; \
      *) echo "unsupported arch $TARGETARCH" >&2; exit 1;; esac; \
    curl -fsSLo /usr/local/bin/kubectl \
      "https://dl.k8s.io/release/${KUBECTL_VERSION}/bin/linux/${TARGETARCH}/kubectl"; \
    echo "${sum}  /usr/local/bin/kubectl" | sha256sum -c -; \
    chmod 0755 /usr/local/bin/kubectl

RUN pip install --no-cache-dir "holmesgpt==${HOLMES_VERSION}" \
    && pip freeze > /opt/holmes-freeze.txt

# Unprivileged user with an empty home: nothing for the shell tool to find but our mounts.
RUN useradd --create-home --uid 10001 holmes
# The real kubectl moves out of PATH; `kubectl` becomes the baseline's guard (image_tools.py).
RUN mkdir -p /usr/local/lib/verdict && mv /usr/local/bin/kubectl /usr/local/lib/verdict/kubectl
COPY runner.py image_tools.py baseline_tools.py /opt/verdict/
RUN chmod 0755 /opt/verdict/image_tools.py \
    && for c in kubectl jaeger-api commit-diff; do ln -s /opt/verdict/image_tools.py "/usr/local/bin/$c"; done
# sha256 of eval/verdict_eval/baseline/tools.py at build time; preflight refuses a stale image.
ARG GUARD_SHA=unknown
LABEL org.verdict.guard-sha256=$GUARD_SHA
USER holmes
WORKDIR /home/holmes
# TEMPERATURE=none: Holmes sends no temperature (holmes/common/env_vars.py), like the baseline.
ENV KUBECONFIG=/in/kubeconfig \
    MODEL_LIST_FILE_LOCATION=/in/model_list.yaml \
    HOLMES_TOOL_RESULT_STORAGE_PATH=/tmp/.holmes \
    TEMPERATURE=none \
    PYTHONUNBUFFERED=1
ENTRYPOINT ["python", "/opt/verdict/runner.py"]
