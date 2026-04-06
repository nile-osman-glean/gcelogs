import subprocess
from typing import Tuple


def run_gcloud(argv: list[str]) -> str:
    proc = subprocess.run(
        argv,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    if proc.returncode != 0:
        raise RuntimeError(
            f"{' '.join(argv)}\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}"
        )
    return proc.stdout


def sink_name_for_project(project_id: str) -> str:
    return f"glean-{project_id}-pubsub-sink"


def create_pubsub_log_sink(project_id: str, topic: str) -> Tuple[str, str]:
    """
    gcloud logging sinks create glean-{project_id}2-pubsub-sink
    -> pubsub.googleapis.com/projects/{project_id}/topics/{topic}
    """
    name = sink_name_for_project(project_id)
    destination = f"pubsub.googleapis.com/projects/{project_id}/topics/{topic}"
    log_filter = f'logName="projects/{project_id}/logs/glean-customer-event"'
    out = run_gcloud(
        [
            "gcloud",
            "logging",
            "sinks",
            "create",
            name,
            destination,
            "--project",
            project_id,
            "--log-filter",
            log_filter,
        ]
    )
    return name, out


def describe_pubsub_log_sink(project_id: str, sink_name: str) -> str:
    return run_gcloud(
        [
            "gcloud",
            "logging",
            "sinks",
            "describe",
            sink_name,
            "--project",
            project_id,
        ]
    )
