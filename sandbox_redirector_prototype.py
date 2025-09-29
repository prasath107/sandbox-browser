# Sandbox Redirector - Prototype

This repository is a single-file prototype + supporting files for an app that *redirects links and new shared files into a sandbox* so they can be inspected safely before opening on the host. It's designed as a starting point you can run locally and adapt.

---

## Project layout (single-file prototype + extras)

- README.md (this content)
- Dockerfile.sandbox  # image used to download & scan content
- main.py             # FastAPI backend + simple redirect-workflow
- requirements.txt
- examples/            # example curl commands

---

## Goals & approach (short)

1. Accept a URL or uploaded file from the user (API endpoint / web UI).
2. For each item, spin up an ephemeral sandbox container (Docker) and: 
   - download the URL or copy the uploaded file into the container
   - run basic static checks: file type, size, antivirus (clamav), simple heuristics
   - (optional) render in a headless browser inside the sandbox for dynamic analysis
3. Produce an inspection report and a sandboxed preview URL (read-only) — the host is never exposed to the raw untrusted artifact.
4. Optionally configure a browser extension or system proxy to send links to the app instead of opening them directly.

Notes: This is a prototype. Production-grade sandboxing requires careful hardening, kernel isolation (VMs), network egress controls, resource quotas, and careful threat modeling.

---

## Dockerfile.sandbox

```
# Dockerfile.sandbox
FROM ubuntu:22.04

# Minimal tools to download & scan
RUN apt-get update && apt-get install -y curl ca-certificates clamav clamav-daemon file python3 python3-pip && \
    rm -rf /var/lib/apt/lists/*

# Update clamav db on container start
COPY entrypoint.sh /entrypoint.sh
RUN chmod +x /entrypoint.sh

WORKDIR /work
ENTRYPOINT ["/entrypoint.sh"]
```

---

## entrypoint.sh

```
#!/bin/bash
# update signatures then sleep to keep container alive for a short job
freshclam || true
# run passed command
exec "$@"
```

---

## main.py (FastAPI prototype)

```python
from fastapi import FastAPI, UploadFile, File, Form
from fastapi.responses import JSONResponse, RedirectResponse
import uuid
import os
import shutil
import subprocess
import time
from pydantic import BaseModel

app = FastAPI(title="Sandbox Redirector - Prototype")

SANDBOX_IMAGE = os.environ.get("SANDBOX_IMAGE", "sandbox:latest")
WORKDIR = "/tmp/sandbox_redirector"
os.makedirs(WORKDIR, exist_ok=True)

class JobResult(BaseModel):
    job_id: str
    status: str
    report: dict


def run_in_sandbox_local(host_path: str, container_workdir: str = "/work"):
    """Run the sandbox Docker container, copy the file, run checks, return report.
    This uses the docker CLI for portability in this prototype.
    """
    job_id = str(uuid.uuid4())
    container_name = f"sb_{job_id[:8]}"
    try:
        # run container in detached mode (short-lived)
        cmd = [
            "docker", "run", "--rm", "--name", container_name,
            "-v", f"{host_path}:{container_workdir}/artifact:ro",
            SANDBOX_IMAGE,
            "/bin/bash", "-lc",
            "file -b /work/artifact || true; clamscan --no-summary /work/artifact || true; echo EXITCODE:$?"
        ]
        output = subprocess.check_output(cmd, stderr=subprocess.STDOUT, timeout=120).decode('utf-8', errors='ignore')
        report = {"raw_output": output}
        return report
    except subprocess.CalledProcessError as e:
        return {"error": "docker error", "output": e.output.decode('utf-8', errors='ignore')}
    except Exception as e:
        return {"error": str(e)}


@app.post("/submit_url")
async def submit_url(url: str = Form(...)):
    # fetch the URL locally into a temp file, then send to sandbox
    job_id = str(uuid.uuid4())
    safe_dir = os.path.join(WORKDIR, job_id)
    os.makedirs(safe_dir, exist_ok=True)
    local_path = os.path.join(safe_dir, "downloaded")
    # Basic download: curl with timeout and size limit
    curl_cmd = ["curl", "-L", "--max-filesize", "50000000", "--connect-timeout", "15", "-sSf", url, "-o", local_path]
    try:
        subprocess.check_output(curl_cmd, stderr=subprocess.STDOUT, timeout=60)
    except subprocess.CalledProcessError as e:
        return JSONResponse({"job_id": job_id, "status": "failed_download", "error": e.output.decode('utf-8', errors='ignore')})
    except Exception as e:
        return JSONResponse({"job_id": job_id, "status": "failed_download", "error": str(e)})

    report = run_in_sandbox_local(local_path)
    return JSONResponse({"job_id": job_id, "status": "completed", "report": report})


@app.post("/upload_file", response_model=JobResult)
async def upload_file(file: UploadFile = File(...)):
    job_id = str(uuid.uuid4())
    safe_dir = os.path.join(WORKDIR, job_id)
    os.makedirs(safe_dir, exist_ok=True)
    local_path = os.path.join(safe_dir, file.filename)
    with open(local_path, "wb") as f:
        shutil.copyfileobj(file.file, f)

    report = run_in_sandbox_local(local_path)
    return JobResult(job_id=job_id, status="completed", report=report)


@app.get("/preview/{job_id}")
async def preview(job_id: str):
    # In a full implementation: return a read-only preview served from an isolated container or object store
    return JSONResponse({"job_id": job_id, "note": "preview not implemented in prototype"})
```

---

## requirements.txt

```
fastapi
uvicorn
pydantic
```

---

## How to build & run (prototype, Linux with Docker)

1. Build the sandbox image:

```bash
# from project root
docker build -f Dockerfile.sandbox -t sandbox:latest .
```

2. Install Python deps and run the app:

```bash
python3 -m pip install -r requirements.txt
uvicorn main:app --host 0.0.0.0 --port 8080
```

3. Submit a URL:

```bash
curl -X POST -F 'url=https://example.com' http://localhost:8080/submit_url
```

4. Upload a file:

```bash
curl -F 'file=@/path/to/suspicious.zip' http://localhost:8080/upload_file
```

---

## Browser integration (ideas)

- Browser Extension: implement a lightweight extension that intercepts link clicks and sends them to `http://localhost:8080/submit_url` then opens the returned preview URL.
- System Proxy: run a local proxy that rewrites navigation to first fetch via the sandbox API (requires implementing an HTTP proxy — e.g., using mitmproxy or a custom proxy server). This prototype does not include the proxy.

---

## Security & hardening notes (must read before production use)

- Docker containers are not perfect isolation — for high-risk content use full VMs / dedicated sandboxing appliances or cloud-based sandboxing.
- Limit container capabilities (use `--cap-drop=ALL`, `--read-only`, seccomp profiles, user namespaces). This prototype runs containers with defaults for simplicity.
- Strictly control container network egress: use `--network none` or run through controlled proxies if you want to block outbound connections.
- Enforce resource limits (`--memory`, `--cpus`, `--pids-limit`).
- Drop sensitive host volumes: avoid mounting host directories into containers.
- Consider automated dynamic analysis (headless Chromium) inside the sandbox but restrict rendering resources and instrument timeouts.

---

## Next steps I can help with (choose any):
- Add a browser extension (Chrome/Firefox) that sends clicked links to this backend.
- Implement a proper HTTP proxy to transparently redirect all browser traffic to sandboxing.
- Replace Docker with QEMU-based VM sandboxes for higher isolation.
- Add a web UI (React/Electron) with job queue, live logs, and preview sandbox.
- Harden the Docker run command with specific capability drops and network rules.

---

If you want, tell me which next step you want and I will extend the prototype (e.g., browser extension or hardened Docker run command).
