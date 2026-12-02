"""The Ad Studio screens (D127): pick a property, check the words and photos,
download the ads and the info pack.

- ``GET  /studio``                       the properties that need marketing work
- ``GET  /studio/{ref}``                 one property: facts, photos, live previews
- ``POST /studio/{ref}/save``            autosave of the form
- ``POST /studio/{ref}/mode``            for sale <-> auction
- ``POST /studio/{ref}/read``            Claude reads the folder's documents (background)
- ``GET  /studio/{ref}/read-status``     polled while that runs
- ``POST /studio/{ref}/pick``            put a photo in a slot / the pack's gallery
- ``GET  /studio/{ref}/photo/{id}/{size}``  a photo from the folder
- ``GET  /studio/{ref}/preview/{kind}``  the live HTML of one output
- ``GET  /studio/{ref}/file/{kind}``     the finished PNG / PDF
- ``GET  /studio/{ref}/download``        every file for the property in one zip
- ``POST /studio/{ref}/publish``         save the set into SharePoint now (D129)
- ``GET  /studio/{ref}/publish-status``  polled while that runs
- ``POST /studio/{ref}/make``            make the ads and/or the info pack and save them to SharePoint (D130)
- ``POST /studio/{ref}/ask``             a change asked for in her own words (background)
- ``GET  /studio/{ref}/ask-status``      polled while that runs
- ``POST /studio/{ref}/ask/{id}/undo``   put back what the latest request changed
- ``POST /studio/{ref}/lesson``          teach the studio something for every future property
- ``GET  /studio/{ref}/lesson/{id}``     polled while Claude words it
- ``GET  /studio/lessons``               everything the team has taught it; turn one off or reword it

Nothing is made or filed until a person presses Make (D130, setting ``studio_auto =
ask``); the studio's 15-minute job (``studio.auto``) only marks filed sets that went
out of date. With ``studio_auto = on`` it works by itself as it did from 24 Nov
2026 (D129): it reads the properties waiting on an ad, files each set, and files
it again when the price, the auction date or someone's words change.
"""

from __future__ import annotations

import logging
import re
import threading
from datetime import date, datetime, timezone
from urllib.parse import quote

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response

from pathlib import Path

from studio import ask as ASK, auto, catalog, facts as F, form as FORM, lessons as LESSONS, prepare, publish, render, state
from studio.sharepoint import store
from studio.writer import writer
from webapp import auth, models

log = logging.getLogger("webapp.studio")
router = APIRouter()
_can = auth.require_role(*auth.OPERATIONS)


def _db(request: Request) -> str:
    return auth.db_path_for(request)


def _tpl(request: Request):
    return request.app.state.templates


def _prop(ref: str) -> catalog.Property:
    if not catalog.available():
        raise HTTPException(503, "The property list (director mirror) can't be read right now.")
    prop = catalog.get(ref)
    if prop is None:
        raise HTTPException(404, f"No open property {ref}")
    return prop


def _load(request: Request, prop: catalog.Property, items: list[catalog.Item]) -> dict:
    return prepare.current(_db(request), prop, items)


_stale = prepare.stale

# One background for the ads in both modes (Nikki, 2 Dec 2026); the aerial is the pack's cover,
# the SAIA banner's and the app icon's.
SLOT_LABELS = {"hero": "Background", "aerial": "Aerial", "photo1": "Photo 1", "photo2": "Photo 2",
               "photo3": "Photo 3"}


# --- the list -----------------------------------------------------------------

@router.get("/studio", response_class=HTMLResponse)
def studio_home(request: Request, user=Depends(_can)):
    ok = catalog.available()
    props = catalog.open_properties() if ok else []
    kits = catalog.kits_for(props) if props else {}
    worked = state.all_rows(_db(request))
    today = date.today()

    sets = publish.all_sets(_db(request))

    def row(p):
        return {"p": p, "kit": kits.get(p.ref, {}), "worked": worked.get(p.ref), "set": sets.get(p.ref),
                "need": need.get(p.ref, "")}

    upcoming = sorted((p for p in props if p.auction_date and p.auction_date >= today), key=lambda p: p.auction_date)
    need = {p.ref: auto.needs_ad(p, kits.get(p.ref, {}), today) for p in props}
    waiting = [p for p in props if need[p.ref] == "waiting"]
    upcoming_rest = [p for p in upcoming if p not in waiting]
    no_ad = [p for p in props if need[p.ref] == "no_ad"]
    # "You worked on" is what people opened or changed, not what the studio did by itself.
    people = {ref: r for ref, r in worked.items() if r["updated_by"]}
    recent = sorted((p for p in props if p.ref in people), key=lambda p: people[p.ref]["updated_at"], reverse=True)[:8]
    return _tpl(request).TemplateResponse(request, "studio_home.html", {
        "user": user, "available": ok,
        "waiting": [row(p) for p in sorted(waiting, key=lambda p: p.auction_date or date.max)],
        "upcoming": [row(p) for p in upcoming_rest],
        "no_ad": [row(p) for p in no_ad],
        "recent": [row(p) for p in recent],
        "everyone": [row(p) for p in props],
        "kit_labels": [(k, label) for k, label, _ in catalog.KIT] + [("infopack", "Info pack")],
        "glance": _glance(_db(request), props, sets, worked),
        "by_itself": auto.by_itself(_db(request)),
    })


def _glance(db: str, props: list, sets: dict, worked: dict) -> dict:
    """The side panel on the list: what needs a person, how the studio is getting on,
    and the newest ads, the studio's and the team's, as pictures."""
    by_ref = {p.ref: p for p in props}
    count = {k: sum(1 for s in sets.values() if s["status"] == k and s["ref"] in by_ref)
             for k in ("saved", "held", "waiting", "ready", "complete")}
    count["preparing"] = sum(1 for r in worked.values() if r["reading"] == "running")
    count["outdated"] = sum(1 for s in sets.values() if s["status"] == "saved" and s.get("outdated") and s["ref"] in by_ref)
    needs = sorted((s for s in sets.values() if s["ref"] in by_ref and (
                        s["status"] in ("held", "failed") or (s["status"] == "saved" and s.get("outdated")))),
                   key=lambda s: s["updated_at"], reverse=True)
    ads, seen, ours = [], set(), set()
    for ref in sets:
        if ref not in by_ref:
            continue
        for name, f in publish.files(db, ref).items():
            ours.add(f["item_id"])
            if name.endswith(" AD.png") and f["status"] == "ours" and f["saved_at"]:
                when = datetime.fromisoformat(f["saved_at"])
                ads.append({"ref": ref, "name": name, "when": when, "who": "Studio",
                            "thumb": f"/studio/{quote(ref)}/saved-thumb/{quote(name)}"})
    for p, item in (catalog.recent_artwork(props) if props else []):
        if item.item_id in ours:      # the studio's own file, once the hourly mirror has it
            continue
        if publish.kind_of(item.name) in ("auction_ad", "forsale_ad") and item.ext in (".png", ".jpg", ".jpeg"):
            ads.append({"ref": p.ref, "name": item.name, "who": "Team",
                        "when": datetime.fromtimestamp(item.modified, timezone.utc),
                        "thumb": f"/studio/{quote(p.ref)}/thumb/{item.item_id}"})
    latest: dict[str, list] = {"Studio": [], "Team": []}
    for a in sorted(ads, key=lambda a: a["when"], reverse=True):
        key = (a["ref"], a["who"])
        if key in seen or len(latest[a["who"]]) == 4:
            continue
        seen.add(key)
        a["label"] = a["when"].astimezone().strftime("%d %b")
        latest[a["who"]].append(a)
    def why(s: dict) -> str:
        if s["status"] == "saved":
            return f"Out of date: {s['outdated']}."
        return s["message"].replace("Not saved yet: ", "").replace(" Press save once it's right.", "")

    return {"count": count, "needs": [{"ref": s["ref"], "p": by_ref[s["ref"]], "why": why(s)} for s in needs[:8]],
            "needs_total": len(needs), "latest": latest, "by_itself": auto.by_itself(db)}


# --- what the team has taught the studio ------------------------------------------------

@router.get("/studio/lessons", response_class=HTMLResponse)
def studio_lessons(request: Request, user=Depends(_can)):
    rows = LESSONS.all_lessons(_db(request))
    return _tpl(request).TemplateResponse(request, "studio_lessons.html", {
        "user": user, "by_scope": LESSONS.as_rows(rows), "scopes": LESSONS.SCOPES, "total": len(rows),
        "labels": {k: f.label for k, f in render.FORMATS.items()},
    })


@router.post("/studio/lessons/{lesson_id}")
async def studio_lesson_edit(lesson_id: int, request: Request, user=Depends(_can)):
    db = _db(request)
    if LESSONS.get(db, lesson_id) is None:
        raise HTTPException(404)
    form = await request.form()
    if "active" in form:
        LESSONS.set_active(db, lesson_id, form.get("active") == "1")
    if form.get("rule"):
        LESSONS.save_rule(db, lesson_id, str(form.get("rule")), str(form.get("scope") or "words"))
    return RedirectResponse("/studio/lessons", status_code=303)


@router.post("/studio/{ref}/lesson", response_class=HTMLResponse)
async def studio_lesson(ref: str, request: Request, user=Depends(_can)):
    prop = _prop(ref)
    db = _db(request)
    form = await request.form()
    said = str(form.get("text") or "").strip()
    kind = str(form.get("kind") or "")
    if not said:
        return HTMLResponse('<p class="muted">Say what was wrong first.</p>')
    lesson_id = LESSONS.add(db, prop.ref, kind if kind in render.FORMATS else "", said, user["email"])
    _in_background(LESSONS.learn, db, lesson_id)
    if form.get("fix") == "1":          # and change it on this property now, as a request
        last = ASK.latest(db, prop.ref)
        if not (last and last["status"] == "running"):
            if state.load(db, prop.ref) is None:
                prepare.current(db, prop, catalog.items(prop))
            _in_background(ASK.run, db, ASK.start(db, prop.ref, said, user["email"]))
        return HTMLResponse("", headers={"HX-Refresh": "true"})
    return studio_lesson_status(ref, lesson_id, request, user)


@router.get("/studio/{ref}/lesson/{lesson_id}", response_class=HTMLResponse)
def studio_lesson_status(ref: str, lesson_id: int, request: Request, user=Depends(_can)):
    prop = _prop(ref)
    lesson = LESSONS.get(_db(request), lesson_id)
    if lesson is None or lesson["ref"] != prop.ref:
        raise HTTPException(404)
    return _tpl(request).TemplateResponse(request, "partials/_studio_lesson.html",
                                          {"p": prop, "lesson": lesson, "scopes": LESSONS.SCOPES})


# --- one property ---------------------------------------------------------------

def _photo_src(ref: str):
    # The pack's photo pages show many photos small: tiles are plenty for a preview.
    return lambda item_id, size: f"/studio/{quote(ref)}/photo/{item_id}/{'tile' if size == 'gallery' else size}"


@router.get("/studio/{ref}", response_class=HTMLResponse)
def studio_edit(ref: str, request: Request, user=Depends(_can)):
    prop = _prop(ref)
    items = catalog.items(prop)
    row = _load(request, prop, items)
    photos = catalog.photos(items)
    picks = render.photo_picks(row["photos"], photos)
    docs = catalog.documents(items)
    return _tpl(request).TemplateResponse(request, "studio_edit.html", {
        "user": user, "p": prop, "row": row, "v": FORM.to_form(row["facts"]), "icons": F.ICONS,
        "photos": photos, "picks": picks, "kit": catalog.kit(items),
        "formats": render.formats_for(row["mode"]),
        "docs": [(k, i) for k in ("report", "lightstone", "valuation", "otp", "infopack", "proposal") for i in docs[k][:2]],
        "names": {f.kind: F.name_for(prop, f.kind, row["mode"]) for f in render.formats_for(row["mode"])},
        "slot_labels": SLOT_LABELS,
        **_sync_ctx(request, prop, items),
        **_ask_ctx(request, prop),
        **_team_ctx(request, prop, items, row["mode"]),
    })


def _team_ctx(request: Request, prop: catalog.Property, items: list, mode: str) -> dict:
    """What the team already made: shown at the top of the page, and in place of the
    studio's preview for any output they have their own file of."""
    team = publish.team_files(_db(request), items, prop.ref)
    newest: dict[str, dict] = {}
    for f in team:
        newest.setdefault(f["kind"], f)
    their_ad = newest.get("auction_ad" if mode == "auction" else "forsale_ad")
    by_format = {"ad": their_ad, "ad2": their_ad, "saia": newest.get("saia"),
                 "icon": newest.get("icon"), "board": newest.get("board"), "infopack": newest.get("infopack"),
                 "billboard": newest.get("billboard"), "reel": newest.get("reel")}
    return {"team": team, "team_for": {k: v for k, v in by_format.items() if v}}


_OUTPUT_WORDS = {"ad": "ad", "ad2": "big-photo ad", "reel": "reel", "saia": "SAIA banner", "icon": "app icon",
                 "board": "board", "billboard": "billboard", "infopack": "info pack"}


def _sync_ctx(request: Request, prop: catalog.Property, items: list | None = None) -> dict:
    """The SharePoint panel: what is filed, whether it is out of date, and what Make
    would make (the ads and the info pack, leaving out what the team made)."""
    db = _db(request)
    items = catalog.items(prop) if items is None else items
    s = publish.get_set(db, prop.ref)
    known = publish.files(db, prop.ref)
    outdated = publish.out_of_date(db, prop, items, s) if s else []
    if s and s["status"] == "saved" and "; ".join(outdated) != (s.get("outdated") or ""):
        publish.set_status(db, prop.ref, outdated="; ".join(outdated))      # the list says the same
    row = prepare.current(db, prop, items)
    mode = row["mode"] if prepare.MODE_CHOSEN in row["edited"] else prepare.auto_mode(prop)
    ours = {f["item_id"] for f in known.values() if f["item_id"]}
    have = publish.parts_of(s) if s and (s.get("saved_at") or s.get("parts")) else set()
    options = []
    for key, label in publish.PARTS.items():
        kinds = publish._to_make(prop, mode, items, known, ours, False, {key})
        words = [_OUTPUT_WORDS[k] for k in kinds]
        if key == "ads" and words:
            words += (["QR codes"] if mode == "auction" else []) + ["posting copy"]
        elif key == "pack" and words:
            words = ["the A4 PDF, in the Info Pack folder"]
        team = not publish.gaps(prop, mode, items, ours, {key})
        options.append({"key": key, "label": label, "what": ", ".join(words), "team": team,
                        "can": bool(kinds), "tick": bool(kinds) and not team, "made": key in have})
    return {"set": s, "set_files": known, "can_save": writer() is not None, "outdated": outdated,
            "make_options": options, "by_itself": auto.by_itself(db),
            "more_parts": [o for o in options if not o["made"] and o["can"] and not o["team"]]}


@router.post("/studio/{ref}/save", response_class=HTMLResponse)
async def studio_save(ref: str, request: Request, user=Depends(_can)):
    prop = _prop(ref)
    db = _db(request)
    row = state.load(db, prop.ref)
    if row is None:
        raise HTTPException(409, "Open the property first.")
    submitted = FORM.from_form(dict(await request.form()))
    changed = FORM.changed_keys(row["facts"], submitted)
    if changed:
        facts = {**row["facts"], **{k: submitted[k] for k in changed}}
        state.save(db, prop.ref, facts=facts, edited=row["edited"] | changed, by=user["email"])
    stamp = datetime.now().strftime("%H:%M")
    return HTMLResponse(f'<span class="muted">Saved {stamp}</span>',
                        headers={"HX-Trigger": "studio-refresh"} if changed else {})


@router.post("/studio/{ref}/mode")
async def studio_mode(ref: str, request: Request, user=Depends(_can)):
    prop = _prop(ref)
    mode = (await request.form()).get("mode")
    if mode in ("forsale", "auction"):
        db = _db(request)
        row = state.load(db, prop.ref)
        facts = dict(row["facts"]) if row else {}
        # The badge follows the mode unless she typed her own.
        if row and "badge" not in row["edited"] and facts.get("sale_kind"):
            facts["badge"] = f"{facts['sale_kind']} {'AUCTION' if mode == 'auction' else 'SALE'}!"
        # Her choice sticks: the studio's own job no longer switches it with the sheets.
        edited = (row["edited"] if row else set()) | {prepare.MODE_CHOSEN}
        state.save(db, prop.ref, mode=mode, facts=facts, edited=edited, by=user["email"])
    return RedirectResponse(f"/studio/{quote(prop.ref)}", status_code=303)


# --- reading the documents ------------------------------------------------------

def _in_background(target, *args) -> None:
    threading.Thread(target=target, args=args, daemon=True).start()


_read_job = prepare.read


@router.post("/studio/{ref}/read", response_class=HTMLResponse)
def studio_read(ref: str, request: Request, user=Depends(_can)):
    prop = _prop(ref)
    db = _db(request)
    row = state.load(db, prop.ref)
    if row and row["reading"] == "running" and not _stale(row["updated_at"]):
        return studio_read_status(ref, request, user)
    state.save(db, prop.ref, reading="running", message="")
    _in_background(_read_job, db, prop.ref, user["email"])
    return studio_read_status(ref, request, user)


@router.get("/studio/{ref}/read-status", response_class=HTMLResponse)
def studio_read_status(ref: str, request: Request, user=Depends(_can)):
    prop = _prop(ref)
    row = state.load(_db(request), prop.ref) or {}
    headers = {}
    if row.get("reading") == "done" and request.headers.get("HX-Request") and request.query_params.get("poll"):
        headers["HX-Refresh"] = "true"   # the form needs the new words
    return _tpl(request).TemplateResponse(request, "partials/_studio_read.html",
                                          {"p": prop, "row": row, "user": user}, headers=headers)


# --- photos -------------------------------------------------------------------

@router.post("/studio/{ref}/pick", response_class=HTMLResponse)
async def studio_pick(ref: str, request: Request, user=Depends(_can)):
    prop = _prop(ref)
    form = await request.form()
    slot, item_id = form.get("slot", ""), form.get("item", "")
    items = catalog.items(prop)
    photos = catalog.photos(items)
    if item_id not in {p.item_id for p in photos}:
        raise HTTPException(400, "Not a photo in this property's folder")
    db = _db(request)
    row = state.load(db, prop.ref)
    # Only what she places herself is stored as hers; the other slots keep
    # following Claude's choice (photos["claude"]) and the studio's rules.
    saved = dict(row["photos"]) if row and row["photos"] else {}
    if slot in state.SLOTS:
        saved[slot] = item_id
    elif slot == "gallery":
        g = render.photo_picks(saved, photos).get("gallery", [])
        saved["gallery"] = [x for x in g if x != item_id] if item_id in g else g + [item_id]
    else:
        raise HTTPException(400, "Unknown slot")
    state.save(db, prop.ref, photos=saved, by=user["email"])
    picks = render.photo_picks(saved, photos)
    return _tpl(request).TemplateResponse(request, "partials/_studio_photos.html", {
        "p": prop, "photos": photos, "picks": picks, "keep_open": True,
        "slot_labels": SLOT_LABELS,
    }, headers={"HX-Trigger": "studio-refresh"})


@router.get("/studio/{ref}/photo/{item_id}/{size}")
def studio_photo(ref: str, item_id: str, size: str, request: Request, user=Depends(_can)):
    if size not in ("tile", "view", "print"):
        raise HTTPException(404)
    prop = _prop(ref)
    item = catalog.find_item(prop, item_id)
    if item is None or not item.is_image:
        raise HTTPException(404)
    try:
        data = store().image(item, size)
    except Exception:
        log.exception("photo %s", item.path)
        raise HTTPException(502, "Couldn't fetch that photo from SharePoint")
    return Response(data, media_type="image/jpeg", headers={"Cache-Control": "private, max-age=86400"})


# --- previews and files ---------------------------------------------------------

def _ctx(request: Request, prop, items, photo_src):
    row = _load(request, prop, items)
    picks = render.photo_picks(row["photos"], catalog.photos(items))
    return row, picks, render.context(prop, row["facts"], picks, row["mode"], photo_src)


@router.get("/studio/{ref}/preview/{kind}", response_class=HTMLResponse)
def studio_preview(ref: str, kind: str, request: Request, user=Depends(_can)):
    if kind not in render.FORMATS:
        raise HTTPException(404)
    prop = _prop(ref)
    items = catalog.items(prop)
    _, _, ctx = _ctx(request, prop, items, _photo_src(prop.ref))
    return HTMLResponse(render.html(kind, ctx))


def _hand_to_proposals(db: str, prop: catalog.Property, files: dict[str, bytes]) -> None:
    """Leave the latest ad where the proposal screen looks for "the platform's
    advert" (DP<n>/artifacts/demo_ad.png), so the properties team can drop it into
    the auction proposal's "Draft Proposed Advert" page with one click."""
    ad = next((data for name, data in files.items() if name.endswith(" AD.png")), None)
    if ad is None:
        return
    try:
        folder = Path(models.get_setting(db, "output_root") or ".") / f"DP{prop.number}" / "artifacts"
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "demo_ad.png").write_bytes(ad)
    except OSError:
        log.exception("could not leave the ad for the proposal screen (%s)", prop.ref)


def _safe_name(name: str) -> str:
    return re.sub(r'[^A-Za-z0-9 ._()&-]', "_", name)


@router.get("/studio/{ref}/file/{kind}")
def studio_file(ref: str, kind: str, request: Request, user=Depends(_can)):
    if kind not in render.FORMATS:
        raise HTTPException(404)
    prop = _prop(ref)
    items = catalog.items(prop)
    row = _load(request, prop, items)
    picks = render.photo_picks(row["photos"], catalog.photos(items))
    try:
        files = render.build(prop, row["facts"], picks, row["mode"], {i.item_id: i for i in items}, kinds=[kind])
    except Exception:
        log.exception("render %s %s", prop.ref, kind)
        raise HTTPException(500, "Making that file failed")
    _hand_to_proposals(_db(request), prop, files)
    name, data = next(iter(files.items()))
    media = {".pdf": "application/pdf", ".mp4": "video/mp4"}.get(name[name.rfind("."):], "image/png")
    return Response(data, media_type=media,
                    headers={"Content-Disposition": f'attachment; filename="{_safe_name(name)}"'})


@router.get("/studio/{ref}/download")
def studio_download(ref: str, request: Request, user=Depends(_can)):
    prop = _prop(ref)
    items = catalog.items(prop)
    row = _load(request, prop, items)
    try:
        files = publish.build(prop, row, items)
    except Exception:
        log.exception("render all %s", prop.ref)
        raise HTTPException(500, "Making the files failed")
    _hand_to_proposals(_db(request), prop, files)
    word = "AUCTION" if row["mode"] == "auction" else "FOR SALE"
    return Response(render.zip_files(files), media_type="application/zip",
                    headers={"Content-Disposition": f'attachment; filename="DP{prop.number} {word} SET.zip"'})


# --- saving into SharePoint (D129) ------------------------------------------------

def _publish_job(db: str, ref: str) -> None:
    try:
        publish.publish(db, catalog.get(ref), writer(), force=True)
    except Exception:
        log.exception("saving %s to SharePoint", ref)
        publish.set_status(db, ref, status="failed", message="Saving to SharePoint failed; try again in a minute.")


@router.post("/studio/{ref}/publish", response_class=HTMLResponse)
def studio_publish(ref: str, request: Request, user=Depends(_can)):
    prop = _prop(ref)
    db = _db(request)
    s = publish.get_set(db, prop.ref)
    if not (s and s["status"] == "saving" and not _stale(s["updated_at"])):
        publish.set_status(db, prop.ref, status="saving", message="")
        _in_background(_publish_job, db, prop.ref)
    return studio_publish_status(ref, request, user)


@router.get("/studio/{ref}/publish-status", response_class=HTMLResponse)
def studio_publish_status(ref: str, request: Request, user=Depends(_can)):
    prop = _prop(ref)
    return _tpl(request).TemplateResponse(request, "partials/_studio_sync.html",
                                          {"p": prop, "user": user, **_sync_ctx(request, prop)})


# --- Make: a person asks for the ads, the info pack or both (D130) ----------------------

def _make_job(db: str, ref: str, by: str, parts: list[str], read: bool) -> None:
    try:
        auto.make(db, ref, by, writer(), parts=parts, read=read)
    except Exception:
        log.exception("making %s", ref)
        publish.set_status(db, ref, status="failed", message="Making it didn't finish; try again in a minute.")
        row = state.load(db, ref)
        if row and row["reading"] == "running":
            state.save(db, ref, reading="failed", message="The read was interrupted; start it again.")


@router.post("/studio/{ref}/make", response_class=HTMLResponse)
async def studio_make(ref: str, request: Request, user=Depends(_can)):
    """Read the documents if they need it, choose the photos, and make and save the
    parts asked for (form or query ``parts``: ads, pack; none: what the set already
    has, or all of it) to SharePoint now."""
    prop = _prop(ref)
    db = _db(request)
    form = await request.form()
    parts = [x for x in list(form.getlist("parts")) + request.query_params.getlist("parts") if x in publish.PARTS]
    if form.get("choose") and not parts:
        return HTMLResponse("Tick the ads, the info pack or both first.")
    s = publish.get_set(db, prop.ref)
    row = state.load(db, prop.ref)
    busy = (s and s["status"] == "saving" and not _stale(s["updated_at"])) or \
        (row and row["reading"] == "running" and not _stale(row["updated_at"]))
    if not busy:
        items = catalog.items(prop)
        if row is None:
            prepare.current(db, prop, items)        # as when the page first opens
        read = auto.wants_read(db, prop.ref, items)
        if read:
            state.save(db, prop.ref, reading="running", message="")
        publish.set_status(db, prop.ref, status="saving", message=(
            "Making: reading the documents and choosing the photos, then saving. About three minutes."
            if read else "Making: making the files and saving them now."))
        _in_background(_make_job, db, prop.ref, user["email"], parts, read)
    if request.query_params.get("from") == "list":
        return HTMLResponse('<span class="badge badge--note" title="Being made now">Making</span>')
    return HTMLResponse("", headers={"HX-Refresh": "true"})


# --- a change asked for in her own words ----------------------------------------------------

def _ask_ctx(request: Request, prop: catalog.Property) -> dict:
    asks = ASK.history(_db(request), prop.ref)
    return {"asks": asks, "ask": asks[0] if asks else None}


@router.post("/studio/{ref}/ask", response_class=HTMLResponse)
async def studio_ask(ref: str, request: Request, user=Depends(_can)):
    prop = _prop(ref)
    db = _db(request)
    text = str((await request.form()).get("text") or "").strip()
    last = ASK.latest(db, prop.ref)
    if text and not (last and last["status"] == "running"):
        if state.load(db, prop.ref) is None:
            prepare.current(db, prop, catalog.items(prop))
        _in_background(ASK.run, db, ASK.start(db, prop.ref, text, user["email"]))
    return studio_ask_status(ref, request, user)


@router.get("/studio/{ref}/ask-status", response_class=HTMLResponse)
def studio_ask_status(ref: str, request: Request, user=Depends(_can)):
    prop = _prop(ref)
    ctx = _ask_ctx(request, prop)
    headers = {}
    if ctx["ask"] and ctx["ask"]["status"] != "running" and request.headers.get("HX-Request") \
            and request.query_params.get("poll"):
        headers["HX-Refresh"] = "true"   # the fields and previews need the change
    return _tpl(request).TemplateResponse(request, "partials/_studio_ask.html",
                                          {"p": prop, "user": user, **ctx}, headers=headers)


@router.post("/studio/{ref}/ask/{ask_id}/undo", response_class=HTMLResponse)
def studio_ask_undo(ref: str, ask_id: int, request: Request, user=Depends(_can)):
    prop = _prop(ref)
    db = _db(request)
    a = ASK.get(db, ask_id)
    if a is None or a["ref"] != prop.ref:
        raise HTTPException(404)
    if ASK.undo(db, ask_id, user["email"]):
        return HTMLResponse("", headers={"HX-Refresh": "true"})
    return studio_ask_status(ref, request, user)


# --- the team's own files, and the studio's saved ones, as pictures -------------------

def _jpeg(data, *, missing: str = "No preview") -> Response:
    if not data:
        raise HTTPException(404, missing)
    return Response(data, media_type="image/jpeg", headers={"Cache-Control": "private, max-age=3600"})


@router.get("/studio/{ref}/thumb/{item_id}")
def studio_thumb(ref: str, item_id: str, request: Request, user=Depends(_can)):
    """A preview of a file the team saved in the property's ad or info pack folders."""
    prop = _prop(ref)
    item = catalog.find_item(prop, item_id)
    if item is None or item.is_folder or not item.top.startswith(("ADVERT", "INFO PACK")):
        raise HTTPException(404)
    try:
        return _jpeg(store().thumb(item))
    except HTTPException:
        raise
    except Exception:
        log.exception("thumbnail %s", item.path)
        raise HTTPException(502, "Couldn't fetch that preview from SharePoint")


@router.get("/studio/{ref}/open/{item_id}")
def studio_open_team_file(ref: str, item_id: str, request: Request, user=Depends(_can)):
    """The team's file itself, to look at full size (opens in the browser)."""
    prop = _prop(ref)
    item = catalog.find_item(prop, item_id)
    if item is None or item.is_folder or not item.top.startswith(("ADVERT", "INFO PACK")):
        raise HTTPException(404)
    media = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".pdf": "application/pdf",
             ".mp4": "video/mp4"}.get(item.ext, "application/octet-stream")
    try:
        data = store().content(item)
    except Exception:
        log.exception("open %s", item.path)
        raise HTTPException(502, "Couldn't fetch that file from SharePoint")
    return Response(data, media_type=media,
                    headers={"Content-Disposition": f'inline; filename="{_safe_name(item.name)}"',
                             "Cache-Control": "private, max-age=600"})


@router.get("/studio/{ref}/saved-thumb/{name}")
def studio_saved_thumb(ref: str, name: str, request: Request, user=Depends(_can)):
    """A preview of a file the studio saved in SharePoint (it may not be in the
    hourly mirror yet, so it is fetched by its own id)."""
    prop = _prop(ref)
    f = publish.files(_db(request), prop.ref).get(name)
    if not f or not f["item_id"] or f["status"] == "removed":
        raise HTTPException(404)
    item = catalog.Item(f["drive_id"], f["item_id"], name, "", name, False, 0, float(abs(hash(f["ctag"])) % 10**9))
    try:
        return _jpeg(store().thumb(item))
    except HTTPException:
        raise
    except Exception:
        log.exception("saved thumbnail %s %s", prop.ref, name)
        raise HTTPException(502, "Couldn't fetch that preview from SharePoint")
