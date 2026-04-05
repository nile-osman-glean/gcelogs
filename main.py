from fastapi import Depends, FastAPI, Header, HTTPException, status
from pydantic import BaseModel
from dotenv import load_dotenv
import hmac
import logging
import os
import re
import shlex
import subprocess

import sink as sink_mod

load_dotenv()

logger = logging.getLogger(__name__)

app = FastAPI()

_ENV_API_KEY = "VAULT_ACTIVATOR_API_KEY"
_configured_key = os.environ.get(_ENV_API_KEY, "").strip()
if not _configured_key:
    logger.warning(
        "%s is not set; protected routes accept requests without an API key",
        _ENV_API_KEY,
    )


def _constant_time_key_equal(provided: str, expected: str) -> bool:
    try:
        return hmac.compare_digest(
            provided.encode("utf-8"),
            expected.encode("utf-8"),
        )
    except (TypeError, ValueError):
        return False


def verify_api_key(
    x_api_key: str | None = Header(default=None, alias="X-Api-Key"),
) -> None:
    if not _configured_key:
        return
    provided = (x_api_key or "").strip()
    if not provided or not _constant_time_key_equal(provided, _configured_key):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or missing X-Api-Key header",
        )


class ActivateVaultRequest(BaseModel):
    vault_key_command: str
    glean_project_id: str | None = None
    account_email: str | None = None


class CreatePubsubSinkRequest(BaseModel):
    project_id: str
    topic: str
    describe_after: bool = True


def run(cmd: str):
    proc = subprocess.run(
        cmd,
        shell=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    if proc.returncode != 0:
        raise RuntimeError(f"{cmd}\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}")
    return proc.stdout


@app.post("/vault/activate", dependencies=[Depends(verify_api_key)])
def activate_vault_key(req: ActivateVaultRequest):
    # 1) Parse secret name and key path from pasted command
    #    Example: gcloud secrets versions access latest \
    #             --secret=vault-key-support-sandbox \
    #             --project=scio-secrets > /tmp/vault-key-support-sandbox.json
    m_secret = re.search(r"--secret=([^\s]+)", req.vault_key_command)
    m_redirect = re.search(r">\s*(\S+)", req.vault_key_command)

    if not m_secret or not m_redirect:
        raise HTTPException(
            status_code=400,
            detail="Could not parse --secret=... or output path from vault_key_command.",
        )

    secret_name = m_secret.group(1)  # e.g. vault-key-support-sandbox
    key_path = m_redirect.group(1)  # e.g. /tmp/vault-key-support-sandbox.json

    # Derive instance name from secret, if not provided
    instance_name = secret_name.replace("vault-key-", "", 1)
    glean_project_id = req.glean_project_id or instance_name

    try:
        # 2) Optional: set account
        if req.account_email:
            run(f"gcloud config set account {shlex.quote(req.account_email)}")

        # 3) Re-run the secrets access to make sure key exists at key_path
        run(req.vault_key_command)

        # 4) Create / activate config
        # create may fail if exists; ignore error
        subprocess.run(
            f"gcloud config configurations create {shlex.quote(glean_project_id)}",
            shell=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        run(
            f"gcloud config configurations activate {shlex.quote(glean_project_id)}"
        )

        # 5) Activate service account
        run(
            "gcloud auth activate-service-account "
            f"--key-file={shlex.quote(key_path)}"
        )

        # 6) Set project
        run(
            "gcloud config set project "
            f"{shlex.quote(glean_project_id)}"
        )

    except RuntimeError as e:
        raise HTTPException(status_code=500, detail=str(e))

    return {
        "success": True,
        "message": (
            f"Activated vault key {secret_name} for project '{glean_project_id}'."
        ),
    }


# GCP project id: 6–30 chars, lowercase letter start, letters/digits/hyphens.
_PROJECT_ID_RE = re.compile(r"^[a-z][-a-z0-9]{4,28}[a-z0-9]$")


def _validate_project_id(value: str) -> str:
    v = value.strip()
    if not v or v != value:
        raise HTTPException(
            status_code=400,
            detail="project_id must be non-empty with no surrounding whitespace.",
        )
    if not _PROJECT_ID_RE.match(v):
        raise HTTPException(
            status_code=400,
            detail=(
                "project_id must be a valid GCP project id "
                "(6–30 chars, lowercase letters, digits, hyphens)."
            ),
        )
    return v


def _validate_topic_id(value: str) -> str:
    v = value.strip()
    if not v or v != value:
        raise HTTPException(
            status_code=400,
            detail="topic must be non-empty with no surrounding whitespace.",
        )
    if len(v) > 255 or any(c in "\n\r\0" for c in v):
        raise HTTPException(status_code=400, detail="topic is invalid or too long.")
    return v


@app.post("/pubsub/sink", dependencies=[Depends(verify_api_key)])
def create_pubsub_sink(req: CreatePubsubSinkRequest):
    project_id = _validate_project_id(req.project_id)
    topic = _validate_topic_id(req.topic)

    try:
        sink_name, create_stdout = sink_mod.create_pubsub_log_sink(project_id, topic)
        describe_text: str | None = None
        if req.describe_after:
            describe_text = sink_mod.describe_pubsub_log_sink(project_id, sink_name)
    except RuntimeError as e:
        raise HTTPException(status_code=500, detail=str(e))

    return {
        "success": True,
        "message": (
            f"Created logging sink '{sink_name}' for project '{project_id}' "
            f"→ topic '{topic}'."
        ),
        "sink_name": sink_name,
        "destination": (
            f"pubsub.googleapis.com/projects/{project_id}/topics/{topic}"
        ),
        "create_output": (create_stdout or "").strip() or None,
        "describe_output": describe_text,
    }
