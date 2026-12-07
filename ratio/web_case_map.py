"""Case map routes (FEATURE_CASE_MAP): connections on the case page,
the topic map, link confirm/reject/add. All 404 when off.

Demo is read-only and sees a link only when BOTH documents are
source_type = 'public'; licensed/private titles never leak.
"""

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse

from ratio.auth import require_user, require_write_user
from ratio.case_links import (
    citation_suggestion,
    court_rank,
    distinctive_parties,
    name_suggestion,
    same_proceedings,
    same_proceedings_direction,
)
from ratio.db import connect, log_event
from ratio.features import case_map_enabled
from ratio.template_env import shared_templates

templates = shared_templates()

router = APIRouter(prefix="/map")

RELATIONS = ("cites", "followed", "applied", "distinguished", "overruled", "same_proceedings")


def _map_on() -> bool:
    return case_map_enabled()


def _document_paras(cur, document_id: int) -> list[dict]:
    cur.execute(
        "SELECT para_no, text FROM paragraphs WHERE document_id = %s ORDER BY para_no",
        (document_id,),
    )
    return [{"para_no": r[0], "text": r[1]} for r in cur.fetchall()]


def _brief_field(cur, document_id: int, name: str) -> str:
    cur.execute(
        """
        SELECT bf.value FROM brief_fields bf
        JOIN briefs b ON b.id = bf.brief_id
        WHERE b.document_id = %s AND bf.name = %s
        ORDER BY b.id DESC LIMIT 1
        """,
        (document_id, name),
    )
    row = cur.fetchone()
    return (row[0] or "") if row else ""


def scan_document_links(conn, document_id: int, user_id: int) -> int:
    """Compute suggestions for one confirmed brief: outgoing (this doc
    cites others) and incoming (others cite this). Upsert only suggested
    rows; confirmed/edited/rejected rows are never touched. Returns the
    number of suggestions stored."""
    stored = 0
    with conn.cursor() as cur:
        cur.execute(
            """
            SELECT d.id, d.court, d.decided_on, d.title, d.kind
            FROM documents d WHERE d.id = %s AND d.user_id = %s
            """,
            (document_id, user_id),
        )
        row = cur.fetchone()
        if row is None:
            return 0
        this_doc = {"id": row[0], "court": row[1], "decided_on": row[2],
                    "title": row[3], "kind": row[4]}
        cur.execute(
            "SELECT id, court, decided_on, title, kind, source_type FROM documents "
            "WHERE user_id = %s AND kind = 'judgment' AND id <> %s",
            (user_id, document_id),
        )
        others = [
            {"id": r[0], "court": r[1], "decided_on": r[2], "title": r[3],
             "kind": r[4], "source_type": r[5]}
            for r in cur.fetchall()
        ]
        if not others:
            return 0

        citing_paras = _document_paras(cur, document_id)
        this_case_name = _brief_field(cur, document_id, "case_name")
        this_parties = distinctive_parties(this_case_name)

        for other in others:
            other_case_name = _brief_field(cur, other["id"], "case_name")
            other_citation = _brief_field(cur, other["id"], "citation")
            other_parties = distinctive_parties(other_case_name)

            # (d) same proceedings takes precedence over cites
            if this_parties and other_parties and same_proceedings(this_parties, other_parties):
                direction = same_proceedings_direction(this_doc, other)
                if direction is None or direction[0] == direction[1]:
                    continue
                stored += _upsert_suggestion(
                    cur, user_id, direction[0], direction[1], "same_proceedings", None, None
                )
                continue

            # (a) citation match: this document cites the other
            evidence = None
            if other_citation:
                evidence = citation_suggestion(citing_paras, other_citation)
            if evidence is None:
                # (b) name match
                evidence = name_suggestion(citing_paras, other_case_name)
            if evidence is None:
                # incoming: the other document cites THIS one
                other_paras = _document_paras(cur, other["id"])
                this_citation = _brief_field(cur, document_id, "citation")
                inc = None
                if this_citation:
                    inc = citation_suggestion(other_paras, this_citation)
                if inc is None:
                    inc = name_suggestion(other_paras, this_case_name)
                if inc is not None:
                    stored += _upsert_suggestion(
                        cur, user_id, other["id"], document_id, "cites", inc[0], inc[1]
                    )
                continue
            stored += _upsert_suggestion(
                cur, user_id, document_id, other["id"], "cites", evidence[0], evidence[1]
            )
    return stored


def _upsert_suggestion(cur, user_id: int, from_id: int, to_id: int, relation: str,
                       para_no: int | None, quote: str | None) -> int:
    """Insert/refresh a suggestion WITHOUT overwriting her decisions.
    Returns 1 when a row was written or refreshed."""
    if from_id == to_id:
        return 0
    # never store a link without a paragraph containing the match —
    # same_proceedings has no paragraph evidence, so it keeps para NULL
    if relation != "same_proceedings" and (para_no is None or not quote):
        return 0
    cur.execute(
        """
        SELECT id, status FROM case_links
        WHERE user_id = %s AND from_document_id = %s AND to_document_id = %s
        """,
        (user_id, from_id, to_id),
    )
    existing = cur.fetchone()
    if existing is None:
        cur.execute(
            """
            INSERT INTO case_links (user_id, from_document_id, to_document_id, relation,
                                    status, evidence_para_no, evidence_quote)
            VALUES (%s, %s, %s, %s, 'suggested', %s, %s)
            """,
            (user_id, from_id, to_id, relation, para_no, quote),
        )
        return 1
    # she confirmed / rejected / edited this link: leave it entirely alone
    return 0


def links_for_document(cur, user_id: int, document_id: int) -> list[dict]:
    """Links where this document is either endpoint, with display info.
    The other side's title and public flag included for gating."""
    cur.execute(
        """
        SELECT l.id, l.from_document_id, l.to_document_id, l.relation, l.status,
               l.evidence_para_no, l.evidence_quote, l.note,
               df.short_name AS from_short, dt.short_name AS to_short,
               df.source_type AS from_source, dt.source_type AS to_source,
               d.topic AS topic
        FROM case_links l
        JOIN documents df ON df.id = l.from_document_id
        JOIN documents dt ON dt.id = l.to_document_id
        JOIN documents d ON d.id = l.from_document_id
        WHERE l.user_id = %s AND (l.from_document_id = %s OR l.to_document_id = %s)
        ORDER BY l.id
        """,
        (user_id, document_id, document_id),
    )
    rows = cur.fetchall()
    return [
        {
            "id": r[0], "from_id": r[1], "to_id": r[2], "relation": r[3],
            "status": r[4], "para_no": r[5], "quote": r[6], "note": r[7],
            "from_short": r[8], "to_short": r[9],
            "from_public": r[10] == "public", "to_public": r[11] == "public",
            "topic": r[12],
        }
        for r in rows
    ]


@router.get("/connections/{document_id}", response_class=HTMLResponse)
def connections_partial(request: Request, document_id: int,
                        user_id: int = Depends(require_user)):
    """The 'Connections' section content for the case page.

    Owners see their links; the demo role sees only links where BOTH
    documents are source_type = 'public' (seeded demo docs), and never
    a licensed/private title."""
    if not _map_on():
        raise HTTPException(status_code=404)
    demo = request.session.get("role") == "demo"
    with connect() as conn:
        with conn.cursor() as cur:
            if demo:
                # demo's own (seeded, public) documents
                cur.execute(
                    "SELECT id FROM documents WHERE id = %s AND user_id = %s "
                    "AND source_type = 'public'",
                    (document_id, user_id),
                )
            else:
                cur.execute(
                    "SELECT id FROM documents WHERE id = %s AND user_id = %s",
                    (document_id, user_id),
                )
            if cur.fetchone() is None:
                raise HTTPException(status_code=404)
            links = links_for_document(cur, user_id, document_id)
    visible = []
    for link in links:
        if demo and not (link["from_public"] and link["to_public"]):
            continue  # never reveal a licensed/private endpoint
        visible.append(link)
    return templates.TemplateResponse(
        request, "_connections.html",
        {"document_id": document_id, "links": visible, "demo": demo,
         "relations": RELATIONS},
    )


@router.post("/link/{link_id}/confirm")
def confirm_link(request: Request, link_id: int,
                 relation: str = Form("cites"),
                 note: str = Form(""),
                 user_id: int = Depends(require_write_user)):
    if not _map_on():
        raise HTTPException(status_code=404)
    if relation not in RELATIONS:
        raise HTTPException(status_code=400)
    with connect() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT id, from_document_id, to_document_id FROM case_links "
                "WHERE id = %s AND user_id = %s",
                (link_id, user_id),
            )
            row = cur.fetchone()
            if row is None:
                raise HTTPException(status_code=404)
            cur.execute(
                "UPDATE case_links SET status = 'confirmed', relation = %s, note = %s, "
                "updated_at = now() WHERE id = %s",
                (relation, note.strip()[:500], link_id),
            )
            log_event(cur, user_id, "case_link_confirmed", {
                "link_id": link_id, "relation": relation,
                "from_document_id": row[1], "to_document_id": row[2],
            })
        conn.commit()
    return RedirectResponse(f"/review/{row[1]}", status_code=303)


@router.post("/link/{link_id}/reject")
def reject_link(request: Request, link_id: int,
                user_id: int = Depends(require_write_user)):
    if not _map_on():
        raise HTTPException(status_code=404)
    with connect() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT id, from_document_id FROM case_links WHERE id = %s AND user_id = %s",
                (link_id, user_id),
            )
            row = cur.fetchone()
            if row is None:
                raise HTTPException(status_code=404)
            cur.execute(
                "UPDATE case_links SET status = 'rejected', updated_at = now() WHERE id = %s",
                (link_id,),
            )
            log_event(cur, user_id, "case_link_rejected", {"link_id": link_id})
        conn.commit()
    return RedirectResponse(f"/review/{row[1]}", status_code=303)


@router.post("/link/add")
def add_link(request: Request,
             from_document_id: int = Form(...),
             to_document_id: int = Form(...),
             relation: str = Form(...),
             evidence_para_no: int = Form(0),
             note: str = Form(""),
             user_id: int = Depends(require_write_user)):
    """Add a link by hand. Both documents must be hers; the paragraph must
    exist in the citing document."""
    if not _map_on():
        raise HTTPException(status_code=404)
    if relation not in RELATIONS:
        raise HTTPException(status_code=400)
    with connect() as conn:
        with conn.cursor() as cur:
            # both documents belong to her — never across users
            cur.execute(
                "SELECT count(*) FROM documents WHERE id IN (%s, %s) AND user_id = %s",
                (from_document_id, to_document_id, user_id),
            )
            if cur.fetchone()[0] < 2 or from_document_id == to_document_id:
                raise HTTPException(status_code=404)
            quote = None
            para_no = None
            if evidence_para_no:
                cur.execute(
                    "SELECT text FROM paragraphs WHERE document_id = %s AND para_no = %s",
                    (from_document_id, evidence_para_no),
                )
                para = cur.fetchone()
                if para is None:
                    raise HTTPException(status_code=400, detail="Paragraph not found")
                para_no = evidence_para_no
                quote = " ".join(para[0].split()[:30])
            cur.execute(
                """
                INSERT INTO case_links (user_id, from_document_id, to_document_id, relation,
                                        status, evidence_para_no, evidence_quote, note)
                VALUES (%s, %s, %s, %s, 'confirmed', %s, %s, %s)
                ON CONFLICT (user_id, from_document_id, to_document_id)
                DO UPDATE SET relation = EXCLUDED.relation, status = 'confirmed',
                              evidence_para_no = EXCLUDED.evidence_para_no,
                              evidence_quote = EXCLUDED.evidence_quote,
                              note = EXCLUDED.note, updated_at = now()
                """,
                (user_id, from_document_id, to_document_id, relation,
                 para_no, quote, note.strip()[:500]),
            )
            log_event(cur, user_id, "case_link_added", {
                "from_document_id": from_document_id, "to_document_id": to_document_id,
                "relation": relation,
            })
        conn.commit()
    return RedirectResponse(f"/review/{from_document_id}", status_code=303)


@router.get("/topic/{topic}", response_class=HTMLResponse)
def topic_map(request: Request, topic: str, user_id: int = Depends(require_user)):
    """Server-rendered SVG map of one topic: cases left to right by
    decided_on, confirmed links as labelled arrows, suggested dashed."""
    if not _map_on():
        raise HTTPException(status_code=404)
    with connect() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT d.id, d.short_name, d.decided_on, d.court
                FROM documents d
                WHERE d.user_id = %s AND d.kind = 'judgment' AND d.topic = %s
                ORDER BY d.decided_on NULLS LAST, d.id
                """,
                (user_id, topic),
            )
            cases = [
                {"id": r[0], "name": r[1] or "(unnamed)", "decided_on": r[2], "court": r[3] or ""}
                for r in cur.fetchall()
            ]
            if not cases:
                raise HTTPException(status_code=404)
            ids = [c["id"] for c in cases]
            cur.execute(
                """
                SELECT l.from_document_id, l.to_document_id, l.relation, l.status
                FROM case_links l
                WHERE l.user_id = %s AND l.status <> 'rejected'
                  AND l.from_document_id = ANY(%s) AND l.to_document_id = ANY(%s)
                """,
                (user_id, ids, ids),
            )
            links = [
                {"from": r[0], "to": r[1], "relation": r[2], "status": r[3]}
                for r in cur.fetchall()
            ]
    # SVG layout: cases evenly spaced left to right, one row of arrows below
    node_w, node_h, gap = 150, 60, 60
    width = max(len(cases) * (node_w + gap), 400)
    svg_cases = []
    positions = {}
    for i, c in enumerate(cases):
        x = i * (node_w + gap)
        positions[c["id"]] = (x + node_w / 2, 30 + node_h / 2)
        svg_cases.append({
            "x": x, "y": 30, "label": c["name"][:22],
            "date": c["decided_on"].strftime("%d %b %Y") if c["decided_on"] else "",
        })
    svg_links = []
    for link in links:
        if link["from"] in positions and link["to"] in positions:
            x1, y1 = positions[link["from"]]
            x2, y2 = positions[link["to"]]
            svg_links.append({
                "x1": x1, "y1": 30 + node_h, "x2": x2, "y2": 30 + node_h,
                "label": link["relation"],
                "dashed": link["status"] == "suggested",
                "confirmed": link["status"] == "confirmed",
            })
    return templates.TemplateResponse(
        request, "topic_map.html",
        {
            "topic": topic, "cases": svg_cases, "links": svg_links,
            "width": width, "height": 240,
        },
    )