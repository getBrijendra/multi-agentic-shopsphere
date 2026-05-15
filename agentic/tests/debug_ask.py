"""Run one question through the full agent graph as a persona, without the browser.
    .venv\\Scripts\\python -m tests.debug_ask --user farah --q "Order count by status. Post it to Slack."
Put breakpoints in app/agents.py, app/tools.py, app/governance.py or app/actions.py.
"""
import argparse
import json

from app.agents import ask
from app.auth import login, verify

p = argparse.ArgumentParser()
p.add_argument("--user", default="farah")
p.add_argument("--q", required=True)
args = p.parse_args()

user = verify(login(args.user, "Passw0rd!")["access_token"])
print(f"==== {user.username} {user.roles}\nQ: {args.q}\n")
r = ask(user, args.q)

for s in r["steps"]:
    t = s["type"]
    if t == "context":
        print(f"[context] " + ", ".join(f"{k}:{'allow' if a['allow'] else 'DENY'}{' masked=' + str(a['masked']) if a['masked'] else ''}"
                                      for k, a in s["access"].items()))
    elif t == "route":
        print(f"[supervisor] -> {s['next']}: {s['reason']}" + (f"\n    task: {s['task']}" if s["task"] else ""))
    elif t == "tool":
        status = "ok" if s.get("ok") else ("NEEDS AUTH" if s.get("needs_authorization") else "BLOCKED")
        print(f"  [{s['agent']}] {s['tool']} {status} {json.dumps(s.get('args'), default=str)[:200]}")
        for d in s.get("decisions") or []:
            if not d["allow"] or d["masked_columns"]:
                print(f"      OPA {d['dataset']}: {d['reason']}")
        if s.get("error"):
            print(f"      error: {s['error'][:300]}")
        if s.get("needs_authorization"):
            print(f"      connect: {s['needs_authorization']}")
    elif t == "finding":
        print(f"[{s['agent']}] finding ({s['ms'] / 1000:.1f}s): {s['result'][:300]}")

print(f"\n---- answer ({r['seconds']}s, datasets {r['datasets']}) ----\n{r['answer']}")
for url in r["authorizations"]:
    print(f"\nOpen to connect the app, then run again: {url}")
