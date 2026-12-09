ARG BASE_IMAGE=swarm-phase0:local
FROM ${BASE_IMAGE}
USER root
RUN mkdir -p /workspace/repo /opt/swarmbridge && chown -R node:node /workspace
COPY server/src/swarmbridge/worker.py /opt/swarmbridge/worker.py
USER node
WORKDIR /workspace/repo
ENV PYTHONDONTWRITEBYTECODE=1
ENTRYPOINT ["python3", "-u", "/opt/swarmbridge/worker.py"]
