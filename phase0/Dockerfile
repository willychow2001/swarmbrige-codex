FROM node:22-bookworm-slim@sha256:be979e5523c76fa4d5ca4ebd3099078f220aa47ec39c48ad5b5df9314debd6eb
RUN apt-get update && apt-get install -y --no-install-recommends ca-certificates curl git python3 squid procps && rm -rf /var/lib/apt/lists/*
RUN npm install --global @openai/codex@0.173.0
COPY vendor/agy-linux-amd64.json /opt/phase0/agy-release.json
RUN python3 -c 'import json,urllib.request,hashlib,tarfile; m=json.load(open("/opt/phase0/agy-release.json")); p="/tmp/agy.tar.gz"; urllib.request.urlretrieve(m["url"],p); assert hashlib.sha512(open(p,"rb").read()).hexdigest()==m["sha512"]; t=tarfile.open(p); f=t.extractfile("antigravity"); open("/usr/local/bin/agy","wb").write(f.read())' && chmod 0555 /usr/local/bin/agy && rm /tmp/agy.tar.gz
COPY probe.py /opt/phase0/probe.py
COPY live_codex.py /opt/phase0/live_codex.py
COPY live_agy.py /opt/phase0/live_agy.py
COPY refresh_codex.py /opt/phase0/refresh_codex.py
COPY profile_lease.py test_profile_lease.py /opt/phase0/
COPY observe_gemini_renewal.py dynamic_tool_probe.py /opt/phase0/
COPY supervisor_outcome.py test_supervisor_outcome.py egress_matrix.py read_codex_capacity.py /opt/phase0/
COPY squid.conf /etc/squid/squid.conf
ENV HOME=/home/node
USER node
WORKDIR /home/node
CMD ["sleep", "infinity"]
