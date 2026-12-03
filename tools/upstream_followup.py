"""Plan de volgende broncontrole op main wanneer de GitHub-timer een start overslaat."""
from datetime import datetime, timezone
import json
import os
import time
from urllib.request import Request, urlopen


REPOSITORY = "JA16122000/vitapower-emhass-nl"
WORKFLOW = ".github/workflows/upstream.yml"
INTERVAL_SECONDS = 300


def schedule_next(repository, run_id, api, sleep=time.sleep, now=None):
    if repository != REPOSITORY:
        raise ValueError("De vervolgcontrole hoort uitsluitend bij het openbare VitaPower-project.")
    run = api("GET", f"actions/runs/{run_id}")
    if (run["head_branch"] != "main" or run["path"] != WORKFLOW
            or run["event"] not in {"push", "schedule", "workflow_dispatch"}):
        raise ValueError("Alleen de bronworkflow op main mag een vervolgcontrole aanvragen.")
    started = datetime.fromisoformat(run["created_at"].replace("Z", "+00:00"))
    current = now or datetime.now(timezone.utc)
    sleep(max(0, INTERVAL_SECONDS - (current - started).total_seconds()))

    workflow = api("GET", "actions/workflows/upstream.yml")
    if workflow["state"] != "active":
        print("De bronworkflow is uitgeschakeld. Er wordt geen vervolg aangevraagd.")
        return
    runs = api("GET", "actions/workflows/upstream.yml/runs?branch=main&per_page=100")
    pending = [
        item for item in runs["workflow_runs"]
        if item["id"] != run_id and item["head_branch"] == "main"
        and item["status"] != "completed"
    ]
    if pending:
        print(f"Broncontrole {pending[0]['id']} staat al klaar. Die neemt de vervolgcontrole over.")
        return
    api("POST", "actions/workflows/upstream.yml/dispatches", {"ref": "main"})
    print("De volgende broncontrole is aangevraagd via workflow_dispatch op de actuele main.")


def main():
    repository = os.environ["GITHUB_REPOSITORY"]
    token = os.environ["GH_TOKEN"]

    def api(method, endpoint, payload=None):
        data = None if payload is None else json.dumps(payload).encode()
        request = Request(
            f"https://api.github.com/repos/{REPOSITORY}/{endpoint}", data=data, method=method,
            headers={
                "Authorization": f"Bearer {token}",
                "Accept": "application/vnd.github+json",
                "Content-Type": "application/json",
                "User-Agent": "vitapower-upstream-followup",
            },
        )
        with urlopen(request, timeout=30) as response:
            content = response.read()
        return json.loads(content) if content else None

    schedule_next(repository, int(os.environ["GITHUB_RUN_ID"]), api)


if __name__ == "__main__":
    main()
