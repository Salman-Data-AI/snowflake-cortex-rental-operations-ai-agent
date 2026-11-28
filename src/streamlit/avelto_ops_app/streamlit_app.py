"""Avelto Rental Ops: Streamlit in Snowflake app (container runtime).

Plan docs/plans/06_streamlit_app.md. Five stacked panels, wired one gate at a time:
  P1 KPI Tiles (wired) · P2 Ticket Triage (wired) · P3 Policy Search (wired) · P4 Ask Avelto (wired) · P5 Agent Chat (wired).

Container-runtime notes:
  * Session comes from st.connection("snowflake"); get_active_session() is not usable here.
  * st.cache_data is shared across ALL viewers (not per session as in the warehouse runtime),
    so one cached query serves everyone; ttl bounds staleness (Gold DTs are suspended anyway).
  * st.set_page_config page_title / page_icon / menu_items are unsupported; layout is fine.
"""

import json
import os

import altair as alt
import pandas as pd
import requests
import streamlit as st

st.set_page_config(layout="wide")


@st.cache_resource
def get_session():
    """One Snowpark session for the app process (owner's rights, QUERY_WAREHOUSE = COMPUTE_WH)."""
    return st.connection("snowflake").session()


def run_sql(sql: str) -> pd.DataFrame:
    df = get_session().sql(sql).to_pandas()
    df.columns = [c.lower() for c in df.columns]
    return df


# ---------------------------------------------------------------- P1 KPI Tiles
# Definitions (doc 08 P-D1):
#   revenue_usd   = SUM(fact_reservations.total_amount_usd)   (current FX snapshot)
#   one_way_share = reservations with pickup branch <> return branch / all reservations
#   utilization   = rented car-days of reservations picked up at the branch
#                   / (cars whose current_branch_id = branch x days in the reservation window)
#                   APPROXIMATE: current_branch_id is a snapshot and most rentals are one-way.
KPI_SQL = """
SELECT SUM(total_amount_usd)                                         AS revenue_usd,
       COUNT(*)                                                      AS reservations,
       COUNT_IF(pickup_branch_id <> return_branch_id) / COUNT(*)     AS one_way_share
FROM RENTAL_OPS.GOLD.fact_reservations
"""

UTIL_SQL = """
WITH win   AS (SELECT DATEDIFF(day, MIN(start_date), MAX(end_date)) AS days
               FROM RENTAL_OPS.GOLD.fact_reservations),
     fleet AS (SELECT current_branch_id AS branch_id, COUNT(*) AS cars
               FROM RENTAL_OPS.GOLD.dim_cars GROUP BY 1),
     rent  AS (SELECT pickup_branch_id AS branch_id, SUM(total_days) AS car_days
               FROM RENTAL_OPS.GOLD.fact_reservations GROUP BY 1)
SELECT b.name || ' (' || b.city || ')'                     AS branch,
       COALESCE(f.cars, 0)                                 AS cars,
       COALESCE(r.car_days, 0)                             AS car_days,
       w.days                                              AS window_days,
       COALESCE(r.car_days, 0) / NULLIF(f.cars * w.days, 0) AS utilization
FROM RENTAL_OPS.GOLD.dim_branches b
LEFT JOIN fleet f ON f.branch_id = b.id
LEFT JOIN rent  r ON r.branch_id = b.id
CROSS JOIN win w
"""


@st.cache_data(ttl=3600, show_spinner="Loading KPIs from Gold…")
def load_kpis():
    return run_sql(KPI_SQL), run_sql(UTIL_SQL)


def render_kpi_panel():
    st.subheader("KPI Tiles")
    try:
        kpi, util = load_kpis()
    except Exception as e:  # show the failure in the panel, keep the rest of the app usable
        st.error(f"Could not load KPIs: {e}")
        return

    k = kpi.iloc[0]
    fleet_util = util["car_days"].sum() / (util["cars"].sum() * util["window_days"].iloc[0])

    c1, c2, c3 = st.columns(3)
    c1.metric("Total revenue (USD)", f"${k.revenue_usd:,.0f}",
              help=f"Sum of total_amount_usd over {int(k.reservations):,} reservations (current FX snapshot).",
              border=True)
    c2.metric("One-way rental share", f"{k.one_way_share:.1%}",
              help="Reservations returned to a different branch than the pickup branch.",
              border=True)
    c3.metric("Fleet utilization (approx.)", f"{fleet_util:.1%}",
              help="Rented car-days / (fleet size x days in the reservation window). "
                   "Approximate: cars are counted at their current branch.",
              border=True)

    util = util.assign(utilization_pct=util["utilization"].astype(float) * 100)
    chart = (
        alt.Chart(util)
        .mark_bar(cornerRadiusEnd=4, size=14)
        .encode(
            x=alt.X("utilization_pct:Q", title="Utilization (%, approx.)"),
            y=alt.Y("branch:N", sort="-x", title=None),
            tooltip=[
                alt.Tooltip("branch:N", title="Branch (pickup)"),
                alt.Tooltip("utilization_pct:Q", title="Utilization %", format=".1f"),
                alt.Tooltip("car_days:Q", title="Rented car-days", format=","),
                alt.Tooltip("cars:Q", title="Cars at branch now"),
                alt.Tooltip("window_days:Q", title="Window (days)"),
            ],
        )
        .properties(title="Utilization by branch", height=34 * len(util))
    )
    st.altair_chart(chart, width="stretch")
    with st.expander("Table view"):
        st.dataframe(
            util[["branch", "cars", "car_days", "window_days", "utilization_pct"]]
            .sort_values("utilization_pct", ascending=False),
            hide_index=True,
            column_config={"utilization_pct": st.column_config.NumberColumn("utilization %", format="%.1f")},
        )


# ---------------------------------------------------------------- P2 Ticket Triage
# All 300 tickets are loaded once (shared cache) and filtered in pandas: filter changes cost no queries.
# ai_category = AI_CLASSIFY (Silver), ai_sentiment = AI_SENTIMENT label (Silver side table, doc 08 P-D2).
# created_date is a DATE (242 distinct days for 300 tickets), so ticket_id breaks ties.
TICKETS_SQL = """
SELECT ticket_id, created_date, ai_category, ai_sentiment, status, channel, ticket_body
FROM RENTAL_OPS.GOLD.support_tickets_enriched
ORDER BY created_date DESC, ticket_id DESC
"""
SENTIMENT_ORDER = ["negative", "mixed", "neutral", "positive", "unknown"]


@st.cache_data(ttl=3600, show_spinner="Loading tickets from Gold…")
def load_tickets():
    return run_sql(TICKETS_SQL)


def render_triage_panel():
    st.subheader("Ticket Triage")
    try:
        tickets = load_tickets()
    except Exception as e:
        st.error(f"Could not load tickets: {e}")
        return

    f1, f2, f3 = st.columns([2, 2, 1])
    sentiments = [s for s in SENTIMENT_ORDER if s in set(tickets["ai_sentiment"].dropna())]
    pick_sent = f1.multiselect("AI sentiment", sentiments, placeholder="All sentiments")
    pick_cat = f2.multiselect("AI category", sorted(tickets["ai_category"].dropna().unique()),
                              placeholder="All categories")
    limit = f3.number_input("Most recent", min_value=5, max_value=300, value=25, step=5)

    view = tickets
    if pick_sent:
        view = view[view["ai_sentiment"].isin(pick_sent)]
    if pick_cat:
        view = view[view["ai_category"].isin(pick_cat)]
    view = view.head(int(limit))

    st.caption(f"{len(view)} most recent of {len(tickets)} tickets · "
               f"{(view['ai_sentiment'] == 'negative').sum()} negative in view · "
               "category = AI_CLASSIFY, sentiment = AI_SENTIMENT label (both precomputed in Silver)")
    st.dataframe(
        view, hide_index=True,
        column_config={
            "ticket_id": st.column_config.NumberColumn("ticket", format="%d"),
            "created_date": st.column_config.DateColumn("created"),
            "ai_category": "AI category",
            "ai_sentiment": "AI sentiment",
            "ticket_body": st.column_config.TextColumn("ticket text (PII-redacted)", width="large"),
        },
    )


# ---------------------------------------------------------------- P3 Policy Search
# SEARCH_PREVIEW on GOLD.policy_search (hybrid: text index + arctic-embed-l-v2.0 vectors + reranker).
# SEARCH_PREVIEW needs CONSTANT arguments, so the request JSON is spliced in as an escaped literal
# (same escaping as GOLD.answer_policy_question: backslash doubled, quote doubled).
# Returned text = chunk_text (citable policy text), not search_text (which also holds doc2query questions).
# Results are cached per (question, k) for all viewers: a repeated question costs nothing.
SEARCH_COLUMNS = ["chunk_id", "document_title", "section_header", "chunk_text"]


def policy_search_sql(question: str, k: int) -> str:
    request = json.dumps({"query": question, "columns": SEARCH_COLUMNS, "limit": int(k)})
    literal = request.replace("\\", "\\\\").replace("'", "''")
    return (
        "SELECT f.index + 1 AS rank, f.value:chunk_id::STRING AS chunk_id, "
        "f.value:document_title::STRING AS document_title, f.value:section_header::STRING AS section_header, "
        "f.value:chunk_text::STRING AS chunk_text, "
        "f.value:\"@scores\":reranker_score::FLOAT AS reranker_score "
        "FROM (SELECT PARSE_JSON(SNOWFLAKE.CORTEX.SEARCH_PREVIEW("
        f"'RENTAL_OPS.GOLD.policy_search', '{literal}')) AS r), "
        "LATERAL FLATTEN(input => r:results) f ORDER BY f.index"
    )


@st.cache_data(ttl=3600, show_spinner="Searching policies…")
def search_policies(question: str, k: int) -> pd.DataFrame:
    return run_sql(policy_search_sql(question, k))


def render_search_panel():
    st.subheader("Policy Search")
    st.caption("Top-ranked policy chunks from the GOLD.policy_search Cortex Search service "
               "(42 chunks from 5 policy documents; reviews and tickets are not indexed).")
    with st.form("policy_search_form", border=False):
        c1, c2 = st.columns([5, 1])
        question = c1.text_input("Question", placeholder="e.g. What happens if I cancel less than 24 hours before pickup?",
                                 label_visibility="collapsed", max_chars=500)
        k = c2.selectbox("Top k", [3, 5, 10], index=1, label_visibility="collapsed")
        submitted = st.form_submit_button("Search", icon=":material/search:")
    if submitted:
        st.session_state["search_q"] = (question.strip(), k)
    q = st.session_state.get("search_q")
    if not q or not q[0]:
        return
    try:
        hits = search_policies(*q)
    except Exception as e:
        st.error(f"Search failed: {e}")
        return
    if hits.empty:
        st.info("No chunks returned.")
        return
    for h in hits.itertuples():
        with st.expander(f"**{h.rank}. {h.document_title}** · {h.section_header}", expanded=h.rank == 1):
            st.markdown(h.chunk_text)
            st.caption(f"chunk `{h.chunk_id}` · reranker score {h.reranker_score:.2f} "
                       "(relative only: not calibrated, not a relevance threshold)")


# ---------------------------------------------------------------- Snowflake REST (container runtime)
# Documented pattern (secrets-and-configuration page): host from env SNOWFLAKE_HOST, OAuth token from
# the file the container mounts; no _snowflake module in this runtime. Token is re-read per call
# (it is rotated), never logged or shown.
TOKEN_FILE = "/snowflake/session/token"


def rest_headers(accept: str = "application/json") -> dict:
    with open(TOKEN_FILE) as f:
        token = f.read().strip()
    return {
        "Content-Type": "application/json",
        "Accept": accept,
        "Authorization": f"Bearer {token}",
        "X-Snowflake-Authorization-Token-Type": "OAUTH",
    }


def rest_url(path: str) -> str:
    host = os.getenv("SNOWFLAKE_HOST")
    if not host:
        raise RuntimeError("SNOWFLAKE_HOST is not set (REST calls only work inside the container runtime).")
    return f"https://{host}{path}"


# ---------------------------------------------------------------- P4 Ask Avelto (Cortex Analyst)
# One Analyst message per NEW question (≈ 0.067 cr, primer §6); answers are cached per question for all
# viewers, so a repeated question costs nothing. Single-turn on purpose: multi-turn chat is P5.
# The generated SQL runs on COMPUTE_WH with owner's rights; results are capped at MAX_ROWS.
SEMANTIC_VIEW = "RENTAL_OPS.GOLD.AVELTO_SEMANTIC_VIEW"
MAX_ROWS = 1000


@st.cache_data(ttl=3600, show_spinner="Asking Cortex Analyst…")
def ask_analyst(question: str) -> dict:
    body = {
        "messages": [{"role": "user", "content": [{"type": "text", "text": question}]}],
        "semantic_view": SEMANTIC_VIEW,
    }
    r = requests.post(rest_url("/api/v2/cortex/analyst/message"), headers=rest_headers(),
                      data=json.dumps(body), timeout=120)
    if r.status_code != 200:
        raise RuntimeError(f"Cortex Analyst HTTP {r.status_code}: {r.text[:500]}")
    return r.json()


@st.cache_data(ttl=3600, show_spinner="Running the generated SQL…")
def run_generated_sql(statement: str) -> pd.DataFrame:
    sql = statement.strip().rstrip(";")
    # Newlines matter: Analyst appends a "-- Generated by Cortex Analyst (request_id …)" comment line,
    # which would swallow a closing parenthesis on the same line.
    return run_sql(f"SELECT * FROM (\n{sql}\n) LIMIT {MAX_ROWS}")


def render_ask_panel():
    st.subheader("Ask Avelto")
    st.caption("Natural-language questions about reservations, revenue, reviews and tickets, answered by "
               "Cortex Analyst over GOLD.avelto_semantic_view. No time dimension yet; "
               "branch / country / region = pickup location.")
    with st.form("ask_form", border=False):
        question = st.text_input("Question", placeholder="e.g. Which pickup country had the most revenue in USD?",
                                 label_visibility="collapsed", max_chars=500)
        submitted = st.form_submit_button("Ask", icon=":material/insights:")
    if submitted:
        st.session_state["ask_q"] = question.strip()
    q = st.session_state.get("ask_q")
    if not q:
        return
    try:
        resp = ask_analyst(q)
    except Exception as e:
        st.error(f"Cortex Analyst call failed: {e}")
        return

    content = resp.get("message", {}).get("content", [])
    texts = [c.get("text", "") for c in content if c.get("type") == "text"]
    sqls = [c for c in content if c.get("type") == "sql"]
    suggestions = [s for c in content if c.get("type") in ("suggestion", "suggestions")
                   for s in (c.get("suggestions") or [])]

    left, right = st.columns([3, 2])
    with left:
        st.markdown("**Answer**")
        for t in texts:
            st.markdown(t)
        if sqls:
            try:
                st.dataframe(run_generated_sql(sqls[0]["statement"]), hide_index=True)
            except Exception as e:
                st.error(f"The generated SQL failed: {e}")
        if suggestions:
            st.markdown("Try one of these instead:")
            for s in suggestions:
                st.markdown(f"- {s}")
        for w in resp.get("warnings") or []:
            st.warning(w.get("message", str(w)))
    with right:
        st.markdown("**Generated SQL**")
        if sqls:
            st.code(sqls[0]["statement"], language="sql")
            vq = (sqls[0].get("confidence") or {}).get("verified_query_used")
            if vq:
                st.caption(f"Verified query used: {vq.get('name')}")
        else:
            st.caption("No SQL generated for this question.")
        st.caption(f"request_id `{resp.get('request_id', '?')}`")


# ---------------------------------------------------------------- P5 Agent Chat (Cortex Agents REST, streamed)
# POST /api/v2/databases/RENTAL_OPS/schemas/GOLD/agents/AVELTO_AGENT:run with stream=true -> SSE events.
# Documented events used: response.status, response.text.delta (data.text), response.tool_use,
# response (final aggregate), error. Everything else (thinking, tables, charts) is ignored here.
# Multi-turn = the chat history is sent as messages (stateless; no threads API), trimmed to the last
# HISTORY_TURNS exchanges to bound tokens. One user message = one agent run ≈ 0.17 cr (doc 07);
# no cache (chat turns are not repeatable inputs). Chat history lives in st.session_state = per viewer.
AGENT_PATH = "/api/v2/databases/RENTAL_OPS/schemas/GOLD/agents/AVELTO_AGENT:run"
HISTORY_TURNS = 3


def sse_events(resp):
    """Minimal SSE parser: yields (event, data_dict) per blank-line-terminated block."""
    event, data_lines = None, []
    for raw in resp.iter_lines(decode_unicode=True):
        if raw is None:
            continue
        if raw == "":
            if data_lines:
                try:
                    yield event, json.loads("\n".join(data_lines))
                except json.JSONDecodeError:
                    pass
            event, data_lines = None, []
        elif raw.startswith("event:"):
            event = raw[6:].strip()
        elif raw.startswith("data:"):
            data_lines.append(raw[5:].lstrip())
    if data_lines:
        try:
            yield event, json.loads("\n".join(data_lines))
        except json.JSONDecodeError:
            pass


def agent_stream(messages, status, run_info):
    """Generator for st.write_stream: yields answer text deltas, reports progress into `status`."""
    r = requests.post(rest_url(AGENT_PATH), headers=rest_headers("text/event-stream"),
                      data=json.dumps({"messages": messages, "stream": True}), stream=True, timeout=(10, 300))
    run_info["request_id"] = next((v for k, v in r.headers.items() if "request-id" in k.lower()), None)
    run_info["http_status"] = r.status_code
    if r.status_code != 200:
        log_agent_turn(run_info)
        raise RuntimeError(f"Cortex Agent HTTP {r.status_code}: {r.text[:500]}")
    r.encoding = "utf-8"
    streamed = False
    for event, d in sse_events(r):
        run_info["events"][event] = run_info["events"].get(event, 0) + 1
        if event == "response.text.delta":
            streamed = True
            yield d.get("text", "")
        elif event == "response.status":
            status.update(label=d.get("message") or d.get("status") or "Working…")
        elif event == "response.tool_use":
            name = d.get("name") or d.get("tool_name") or "tool"
            run_info["tools"].append(name)
            status.write(f"Calling tool `{name}`")
        elif event == "error":
            raise RuntimeError(d.get("message") or json.dumps(d)[:500])
        elif event == "response":
            md = d.get("metadata") or {}
            run_info["run_id"] = md.get("run_id") or d.get("run_id")
            run_info["usage"] = md.get("usage")
            if not streamed:  # fallback: no deltas came, show the aggregated text
                yield "".join(c.get("text", "") for c in d.get("content", []) if c.get("type") == "text")
    log_agent_turn(run_info)


def log_agent_turn(run_info):
    """One JSON line per agent turn on stdout -> container log (SYSTEM$GET_SERVICE_LOGS).
    Ids, tools, event counts and token usage only: no question/answer text, never the token."""
    print("AGENT_TURN " + json.dumps({k: run_info.get(k) for k in
                                      ("request_id", "run_id", "http_status", "tools", "events", "usage")},
                                     default=str), flush=True)


def ids_caption(m) -> str:
    parts = []
    if m.get("tools"):
        parts.append("tools: " + ", ".join(m["tools"]))
    if m.get("run_id"):
        parts.append(f"run_id `{m['run_id']}`")
    if m.get("request_id"):
        parts.append(f"request_id `{m['request_id']}`")
    return " · ".join(parts)


def render_agent_panel():
    st.subheader("Agent Chat")
    st.caption("Multi-turn chat with GOLD.avelto_agent (Cortex Analyst over the semantic view + policy search), "
               "streamed. Each message is one agent run (≈ 0.17 cr); your chat stays in your browser session.")
    history = st.session_state.setdefault("agent_history", [])
    for m in history:
        with st.chat_message(m["role"]):
            st.markdown(m["text"])
            if ids_caption(m):
                st.caption(ids_caption(m))

    prompt = st.chat_input("Ask the Avelto agent…", key="agent_input")
    c1, _ = st.columns([1, 5])
    if c1.button("Clear chat", icon=":material/delete:", disabled=not history):
        st.session_state["agent_history"] = []
        st.rerun()
    if not prompt:
        return

    with st.chat_message("user"):
        st.markdown(prompt)
    recent = history[-2 * HISTORY_TURNS:]
    messages = [{"role": m["role"], "content": [{"type": "text", "text": m["text"]}]} for m in recent]
    messages.append({"role": "user", "content": [{"type": "text", "text": prompt}]})

    run_info = {"tools": [], "events": {}, "request_id": None, "run_id": None}
    with st.chat_message("assistant"):
        status = st.status("Thinking…", expanded=False)
        try:
            answer = st.write_stream(agent_stream(messages, status, run_info))
            status.update(label="Done", state="complete")
        except Exception as e:
            status.update(label="Failed", state="error")
            st.error(f"Agent call failed: {e}")
            if run_info.get("request_id"):
                st.caption(f"request_id `{run_info['request_id']}`")
            return
        reply = {"role": "assistant", "text": answer if isinstance(answer, str) else str(answer),
                 "tools": run_info["tools"], "run_id": run_info.get("run_id"),
                 "request_id": run_info.get("request_id")}
        if ids_caption(reply):
            st.caption(ids_caption(reply))
    history.append({"role": "user", "text": prompt})
    history.append(reply)


# ---------------------------------------------------------------- layout
st.title("Avelto Rental Ops")
st.caption("Rental-operations assistant on Snowflake Cortex · Gold layer · container runtime")

with st.container(border=True, key="panel_kpi"):
    render_kpi_panel()

with st.container(border=True, key="panel_triage"):
    render_triage_panel()

with st.container(border=True, key="panel_search"):
    render_search_panel()

with st.container(border=True, key="panel_ask"):
    render_ask_panel()

with st.container(border=True, key="panel_agent"):
    render_agent_panel()
