"""Plan de volgende broncontrole op main wanneer de GitHub-timer een start overslaat."""
from datetime import datetime, timedelta, timezone
import json
import os
import time
from urllib.request import Request, urlopen


REPOSITORY = "JA16122000/vitapower-emhass-nl"
WORKFLOW = ".github/workflows/upstream.yml"
INTERVAL_SECONDS = 300
SOURCES = {"push", "schedule", "workflow_dispatch"}
ACTIVE = {"queued", "pending", "waiting", "requested", "in_progress"}


def _timestamp(value):
    """Parse a GitHub UTC timestamp. Never infer a timezone from the runner."""
    if isinstance(value, str):
        try:
            stamp = datetime.fromisoformat(value.replace("Z", "+00:00"))
            if stamp.tzinfo is not None:
                return stamp
        except ValueError:
            pass
    return None


def can_take_over(item, run, main_sha, at):
    """A pending check can take over only in its own five-minute window.

    An abandoned dispatch can stay queued for weeks. Neither a rerun nor
    refreshing updated_at makes an old check a replacement for this one.
    """
    if (item.get("head_branch") != "main" or item.get("path") != WORKFLOW
            or item.get("event") not in SOURCES or item.get("status") not in ACTIVE
            or item.get("head_sha") != main_sha or item.get("workflow_id") != run["workflow_id"]
            or type(item.get("id")) is not int or item["id"] == run["id"]):
        return False
    stamp = _timestamp(item.get("created_at"))
    if not stamp or not 0 <= (at - stamp).total_seconds() <= INTERVAL_SECONDS:
        print(f"Broncontrole {item['id']} is niet aantoonbaar actueel en telt niet mee.")
        return False
    return (stamp, item["id"]) > (_timestamp(run["created_at"]), run["id"])


def schedule_next(repository, run_id, api, sleep=time.sleep, now=None):
    if repository != REPOSITORY:
        raise ValueError("De vervolgcontrole hoort uitsluitend bij het openbare VitaPower-project.")
    run = api("GET", f"actions/runs/{run_id}")
    if (run["id"] != run_id or run["head_branch"] != "main" or run["path"] != WORKFLOW
            or run["event"] not in SOURCES):
        raise ValueError("Alleen de bronworkflow op main mag een vervolgcontrole aanvragen.")
    started = _timestamp(run["created_at"])
    if not started:
        raise ValueError("Ontbrekende of ongeldige starttijd van de broncontrole.")
    current = now or datetime.now(timezone.utc)
    if started > current:
        raise ValueError("De starttijd ligt in de toekomst.")
    delay = max(0, INTERVAL_SECONDS - (current - started).total_seconds())
    sleep(delay)

    workflow = api("GET", "actions/workflows/upstream.yml")
    if workflow["state"] != "active":
        print("De bronworkflow is uitgeschakeld. Er wordt geen vervolg aangevraagd.")
        return
    main_sha = api("GET", "git/ref/heads/main")["object"]["sha"]
    if not main_sha or workflow["id"] != run["workflow_id"]:
        raise ValueError("De bronworkflow of de huidige main is niet herkenbaar.")
    runs = api("GET", "actions/workflows/upstream.yml/runs?branch=main&per_page=100")
    at = current + timedelta(seconds=delay) if now else datetime.now(timezone.utc)
    pending = [
        item for item in runs["workflow_runs"]
        if can_take_over(item, run, main_sha, at)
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
