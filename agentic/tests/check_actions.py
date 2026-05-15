"""Check Arcade (Slack / Google Sheets) and LangSmith end to end, without an LLM.
    .venv\\Scripts\\python -m tests.check_actions --user farah --action slack
    .venv\\Scripts\\python -m tests.check_actions --user carlos --action sheet
First run per user prints a connect URL: open it, approve, run again.
"""
import argparse
import json

from app import actions, config
from app.auth import login, verify
from app.tools import action_tools, sql_tool

# governed query per persona that their role may run (and that contains no PII, so sharing is allowed)
QUERIES = {
    "erp": "SELECT status, count(*) AS orders FROM orders GROUP BY status ORDER BY orders DESC",
    "crm": "SELECT segment, count(*) AS customers FROM crm.customers GROUP BY segment ORDER BY customers DESC",
}

p = argparse.ArgumentParser()
p.add_argument("--user", default="farah")
p.add_argument("--action", choices=["slack", "sheet", "both"], default="slack")
p.add_argument("--channel", default=config.SLACK_DEFAULT_CHANNEL)
p.add_argument("--source", choices=["erp", "crm"], help="default: erp for farah/sam/alice, crm for carlos/mia")
args = p.parse_args()

print(f"Arcade key: {'set' if config.ARCADE_API_KEY else 'MISSING'} | LangSmith key: "
      f"{'set' if config.LANGSMITH_API_KEY else 'MISSING'} | OPA: {config.OPA_URL}")
user = verify(login(args.user, "Passw0rd!")["access_token"])
source = args.source or ("crm" if args.user in ("carlos", "mia") else "erp")
print(f"==== {user.username} {user.roles}  source={source}")

# show the raw Arcade response (tools.py summarises it)
_run = actions.run


def _raw_run(*a, **k):
    out = _run(*a, **k)
    print(f"  RAW Arcade {a[1]}: {json.dumps(out, default=str)[:1500]}")
    return out


actions.run = _raw_run

trace, results = [], []
q = json.loads(sql_tool(user, trace, "check", source, results).invoke({"sql": QUERIES[source]}))
print(f"query ok={q['ok']} rows={q.get('row_count')} masked={q.get('masked_columns')} {q.get('error', '')}")
if not q["ok"]:
    raise SystemExit("Query failed; pick another --source for this persona.")

post, export = action_tools(user, trace, "check", results)
if args.action in ("slack", "both"):
    msg = "ShopSphere check: " + ", ".join(f"{list(r.values())[0]}={list(r.values())[1]}" for r in q["rows"][:6])
    print("post_to_slack ->", post.invoke({"message": msg, "channel": args.channel}))
if args.action in ("sheet", "both"):
    print("export_to_sheet ->", export.invoke({"title": f"ShopSphere check ({user.username})"}))

# one tiny LangSmith trace
if config.LANGSMITH_API_KEY:
    from langsmith import traceable

    from app.tracing import _client, trace_context

    @traceable(name="check_actions")
    def ping(note: str) -> dict:
        return {"ok": True, "rows": [{"would": "be hidden"}]}

    with trace_context(user):
        ping("hello")
    _client().flush()
    print(f"LangSmith: look for run 'check_actions' in project '{config.LANGSMITH_PROJECT}' (rows show as <hidden>)")
