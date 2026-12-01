# slsync — Notes

Findings, decisions, test notes, and the bug-report master copies.
**Append new findings here** (live-test results under the matching section;
viewer anomalies go to "Viewer bug report notes"). Dates are UTC.

## Live-testing findings (official SL viewer + Alchemy, Equestrian)

- (2026-11-30 ~22:40–23:10Z; tapple's HUD linksets on Alchemy :9020 and
  official :9021 — slwatch prim-metadata session. Captures:
  `evidence/slsync-capture-9020-primdesc-alchemy-20261201-0010.log` and
  `…-9021-primdesc-official-…` — the file names carry LOCAL time per the
  slsync-tail convention, i.e. 2026-12-01 00:10 local = 23:10Z.)
  - **`link_description` is never transmitted at publication — see B14.**
    `object.publish` answered `link_description: ""` for EVERY child prim on
    BOTH viewers (132/132 on the 133-prim donkey HUD, 253/253 on the 254-prim
    horse HUD), and `object.list` kept answering `""` for minutes afterwards.
    The prims genuinely have descriptions (hand-authored configuration).
  - **The real values arrive as a BURST of `object.update`, one frame per
    prim**: 134 (Alchemy) / 251 (official) frames inside ~15 ms, each
    `changes.linked_objects.modified[]` carrying only `link_id` +
    `link_description`. One hand edit appears to trigger the whole set (only
    one prim's text was new, and its frame came last, 8–17 s after the burst).
    This is very likely the same mechanism behind the 2026-11-26 note "one
    notecard save produced 6 `object.update` frames" on an 8–9 prim object:
    the per-prim reconcile fires for every prim whose transmitted state
    differs from what was published, not just the one touched.
  - **`object.list` reads the same cache as `object.publish`** — `""` before
    the burst, real values after. A client therefore cannot tell a fresh
    publication from a stale snapshot by calling `object.list`.
  - **Two undocumented `object.update` shapes**: one carrying only `owner_id`
    (~200 ms after a publish), and `modified[]` entries carrying only
    `link_id` — no `link_name`, no `link_description`, nothing to act on.
  - **`object.list` INVENTORY drifts with nothing happening in-world**: the
    donkey answered 6 items, then 5, then 0, then 6 across calls minutes
    apart; the horse 10 then 0. Any client that diffs inventories across
    calls must expect a wholesale false "removed".
  - **Publishing a CHILD prim publishes that prim ALONE** (verified by a
    Stop/Explore cycle on a child of the donkey linkset): `object_id` is the
    prim's own id, `linked_objects` is ABSENT, and only that prim's own
    inventory is present; the linkset root is untouched. The spec does not
    say a non-root prim can be published, nor that the payload degrades to a
    single prim.

- (2026-11-30; tapple's wolf object on Alchemy :9020 — slwatch fetch-cost
  session, evidence/slwatch-timing-20261130T2020Z-9020-alchemy-{before,after}.log)
  - **Alchemy `revision` is PRECISE per item; the 2026-11-26 "noisy" label was
    wrong.** It is a per-PRIM asset-write sequence in which each item carries
    the number of its OWN last write. Object: 178 items in one prim holding
    revisions 180..362 — a contiguous block, zero duplicates, two gaps = one
    number per item CREATE plus one per save (which is why the numbers are
    ~360 and not ~6: the counter is per prim, not per item). One notecard save
    moved exactly ONE item's revision: a revision-equality fast path queued 2
    fetches out of 178 (the 2nd was an unrelated failed item, always retried).
    ⇒ slwatch flipped `revisionFastPath` to default ON (its ticket 01).
    Still untested: whether a successful script start/stop bumps it.
  - **A notecard save on Alchemy sends `object.update` and NOTHING else.**
    A catch-all handler logged every notification type the store did not
    consume: ZERO unhandled types arrived across a full session (baseline +
    saves). So `script.compiled` really is script-only, and a hypothetical
    `notecard.changed` frame from Rye would be new information rather than
    something already on the wire.
  - **`object.content.get` is SLOW and concurrent fetches queue somewhere.**
    178-item baseline: 126 s, p50 64 ms but max 11.2 s (`AR menu 2.10.25.luau`,
    167 KB). Concurrency does NOT help and LOSES content: 12 scripts serial
    53.8 s / 0 failures / 690810 bytes; concurrency 4 → 49.7 s, 3 failures,
    424662 bytes; concurrency 8 → 46.9 s, 6 failures, 316627 bytes. Every
    failure was `-32001 Asset fetch timed out` and at concurrency 8 the p50 was
    30074 ms — i.e. requests waited on a queue until the viewer's own 30 s
    asset-fetch timeout fired. WHERE the queue lives is unidentified (viewer
    asset queue vs sim vs asset server — invisible from the WS; tapple: Rye has
    read the websocket code and deemed it terrible), so any bulk-pull tool on
    this wire (slsync `tools/pull-inventory.py`) should stay SERIAL.
    `-32001` is transient — a later retry can succeed.
  - **Official viewer (26.5.1, no `revision` field at all): confirmed the field
    is optional.** A live session on tapple's Shetland object (86 items, 25 of
    them `-32003 Insufficient permissions` no-copy scripts) baselined cleanly
    and a notecard save was detected by text-compare — first fetch, +1 ms.
    With no revision every item in the updated prim must be re-fetched (85
    queued per save), but the coalescing pump kept the queue ≤ item count and
    two saves cost two sweeps, not a multiple.
  - **The viewers publish an object as publish → unpublish → publish.** A
    client that starts fetching on the first `object.publish` keeps calling
    `object.content.get` for items its store has already dropped: measured ~80
    wasted calls on the official viewer. slwatch now abandons queue entries
    whose item left the store.
  - **`-32003 Insufficient permissions` is predictable from the wire and is
    terminal.** `object.content.get` on a script requires PERM_COPY *and*
    PERM_MODIFY; the item's `permissions.owner` mask is transmitted on every
    item, so a client can skip the call. **SCRIPTS ONLY — notecards drift.**
    Full matrix from tapple's permission-test objects, both viewers, 42
    scripts, all four cells, ZERO counterexamples:

    | `PERM_MODIFY` | `PERM_COPY` | Alchemy | official |
    |---|---|---|---|
    | yes | yes | OK (3) | OK (6) |
    | no | yes | -32003 (2) | -32003 (26) |
    | yes | no | -32003 (3) | -32003 (3) |
    | no | no | -32003 (2) | -32003 (2) |

    NOTECARDS: the spec ("notecards require no permission at all") is wrong,
    AND the mask does not predict the answer — a notecard with
    `mod=true copy=false` is **DENIED by Alchemy (2/2) but read by the
    official viewer (3/3)**, while `mod=false copy=false` is OK on both.
    So notecard readability must not be predicted from the mask; attempt it
    and treat a returned -32003 as terminal (different message: "Insufficient
    permissions to read asset"). **The official viewer reading those no-copy
    notecards is a BUG, not drift** (tapple, already reported) — re-test
    notecards once it is fixed, since they may then become mask-predictable
    like scripts. Alchemy's own rule is not a clean predicate either:
    `mod=false copy=false` is OK there while `mod=true copy=false` is denied. An owner can NEVER gain permissions (tapple:
    only the person who gave you the asset can set them; the exploits that
    allowed it were patched years ago), so a terminal verdict is final.
  - **Name-only notecards (no asset attached) answer `-32602 Invalid params:
    Asset not found`** — re-confirmed on tapple's `IMA:Quad,Canine,WolfR,
    WolfSpirit` card; matches the 2026-11-26 note. slwatch now records these
    as empty content instead of an error (an error meant the item was
    re-fetched on EVERY save, since a failed fetch is never revision-skipped).

- (2026-11-27; tapple, re: the three published updater objects on Alchemy :9020)
  - **Editor WS inventory exposes only the two textual asset types.** tapple:
    the pet objects also hold animations, sounds, and some wearable prims, but
    the editor WS deals only in scripts and notecards. Observed: all three
    published updaters' `object.list` inventories contain exactly script +
    notecard items and nothing else. Inventory-based tools (`get`,
    `tools/pull-inventory.py`) can therefore never see or move non-textual
    assets.

- (2026-11-26 afternoon; tapple's USER-INITIATED in-world script saves,
  both viewers — re-check of the "did I ever see script.compiled from
  official?" question)
  - **CONFIRMED: official never emits `script.compiled`** — tapple
    re-checked her own tail on official during the user-initiated saves: 0
    script.compiled (the 2026-11-26 morning matrix stands). Source of the
    original memory (tapple's own diagnosis): she had TWO Alchemy tails open
    (both 9020 — the Nov-22 `--kinds` tail + the 07:36 `--all`; NO 9021
    tail was running — process table ~16:35 local) and had one of the
    Alchemy tails in mind as "the official one".
  - The paired slwatch `--trace` capture (both viewers, ~16:30 local) caught
    handshake + session.ok ONLY — the in-world "Explore in IDE" click did
    NOT publish (button UI bug, B7 desync class; a connected client WAS
    present, so B1's precondition was satisfied; also check the multi-root
    disable — F3). Zero object.* traffic. Not archived to evidence/.
  - **FOLLOW-UP TEST (tapple, same afternoon): a script edit on an
    UNPUBLISHED object in Alchemy → NO script.compiled** (she had never
    tried an unpublished-object edit before). So Alchemy's emission appears
    tied to publication state. Refines the morning mechanism note: the
    notifyAll has no FEATURE gating (any challenge-verified client receives
    it) but the frame is not generated for non-published objects — the
    exact code gate is unconfirmed (the `published &&` guard in sendCompiled
    was documented against the object.update re-fetch; resolving it needs a
    source read of the ALScriptWorkspace path). Question CLOSED (tapple: no
    reruns needed).

- (2026-11-26 morning, both viewers, Equestrian; ATTENDED session with tapple
  — slwatch follow-through: her Firefox 403, B11/B12 re-tests, default scripts)
  - **NEW VIEWER BEHAVIOUR (both viewers): the editor WS refuses browser
    connections.** Any non-empty `Origin` header on the upgrade → HTTP 403
    "Forbidden". Official 26.5.1.44155260796 (Server: WebSocket++/0.8.2): the
    check is NEW — absent from the local source checkout (26.5.0-era
    llwebsocketmgr.cpp has no origin logic); the binary logs
    `onValidate ... refused a connection from origin null`. Alchemy
    26.5.1.68594 (Server: Boost.Beast): in-tree and deliberate —
    llwebsocketmgr.cpp onRequest: "refused a connection from a web page"
    (LL_WARNS_ONCE); the editor-server source comment says "Only a program on
    this machine gets this far, since the server refuses a browser's page
    (acceptOrigin)"; base rule llwebsocketmgr.h:264 `acceptOrigin(origin) {
    return origin.empty(); }` (VIRTUAL — Alchemy could allow origins by
    override; a 5-line change + config in the Alchemy tree). Browsers always
    send Origin on a WS upgrade (file:// → "null") ⇒ a browser can NEVER
    connect to the editor WS directly on either viewer. Consequences:
    slwatch ships a 127.0.0.1-only any-origin pass-through proxy (slwatch
    tools/ws-proxy.mjs, `npm run proxy -- --viewer ws://127.0.0.1:9020`:
    browser → :9030 → viewer; frames verbatim; one upstream conn per tab;
    the challenge PASTE PANEL is unchanged — the file must still be cat'd).
    slsync is unaffected (node `ws` sends no Origin). B10's practical impact
    is LOWER than reported: a browser reaching the viewer is now behind two
    independent gates (the challenge AND the Origin policy); hosted pages
    (e.g. GitHub Pages) are out for the same reason — slwatch is a
    local-file app. 26.5.1's check is deliberate security but worth telling
    Linden about (it silently breaks browser-based local clients; ask for an
    opt-out).
  - **The "Hello, Avatar!" NULL-item frames are SOLVED (closes T4(b)): they
    are the SIM-SEEDED DEFAULT SCRIPTS running once on every script create**
    (tapple: "a public chat message sent by the default script every time a
    new script is created, including when you object.create a new script to
    immediately overwrite it with the script you actually meant to send. ... 
    the script is added by the simulator/server. it does not exist in the
    viewer"). Read back today from two in-world-created default scripts
    (tapple's): LSL default = the classic template —
    `default { state_entry() { llSay(0, "Hello, Avatar!"); }  touch_start(integer total_number) { llSay(0, "Touched."); } }`
    (PUBLIC-channel chat — does NOT arrive over the editor WS, consistent
    with the 2026-11-19 channel finding); Luau default =
    `function LLEvents.touch_start(detected) { ll.Say(0, "Touched.") }` +
    `local function main() { print("Hello, Avatar!") }` + `main()` (Luau
    print DOES arrive: `runtime.debug` channel `owner_say`, NULL item_id,
    empty name, `language: "lsl"` [unreliable per 2026-11-19], the containing
    object's ids). So EVERY script create — in-world or via item create —
    seeds a default that greets once before the real content lands.
  - **LSL RUNS on this grid when saved via the IN-WORLD editor** (tapple's
    LSL owner_say test script, saved in-world, showed running=True on the
    wire; its `reset` re-fired state_entry and the owner_say frame arrived).
    The overnight "LSL does not run" ENVIRONMENT finding was for WS-saved
    scripts (vm settles to mono, sim stops them) — the run-state appears
    SAVE-PATH-DEPENDENT; left OPEN.
  - `\xhh` IS a valid SLuau escape (slua fork Ast/src/Lexer.cpp fixupString
    `case 'x'`: exactly 2 hex digits → that raw byte; tests/Parser.test.cpp
    pins "\xFO"/"\xF"/"\x" as parse errors; documented at
    luau.org/syntax/#string-literals). The overnight agent's reading of the
    lexer (only a/b/f/n/r/t/v via unescape()) was a misread of a partial view.
  - Official viewer popup "script failed to upload" (seen after the
    `default { }` WS save) = a sim-side error/overload signal, NOT a
    compile-failure verdict (tapple: she usually teleports to a different sim
    when she sees it). The grid was flaky all morning (recurring sim
    capability HTTP timeouts in both viewers' logs) — treat saves that hit
    this as inconclusive.
  - slsync `put` now accepts `.lua` as Luau (tapple's CLI simplification had
    dropped `slsync item create`; `.lua` used to infer as notecard — which
    is how this morning's first official probe silently became a notecard)
    and the inventory-name extension strip is removesuffix-based (fixes a
    pre-existing trailing-dot bug: "foo.luau" used to become item "foo.").
    96 unit tests pass; live-verified (created real Luau script items;
    implicit-name re-run updates the existing item).
  - **NEW VIEWER DRIFT (tapple's in-world save test): Alchemy's IN-WORLD
    script-save path broadcasts `script.compiled` INSTEAD of `object.update`.**
    Full matrix, wire-verified (attenuated + unattended captures today and
    overnight):
      official 26.5.1 : WS save → object.update (12 overnight); in-world save
                        → object.update (21 today, incl. tapple's 09:21Z); 0
                        script.compiled ever.
      alchemy 26.5.1  : WS save → object.update only (0 script.compiled
                        overnight); in-world script save → script.compiled
                        ONLY (3 today: 09:13:28Z / 09:19:18Z / 09:19:50Z —
                        each exactly at its logPreparedUpload lsltext line),
                        no object.update; in-world NOTECARD save →
                        object.update as usual (09:12:23Z save → update 09:12:24Z).
    Mechanism (NewAlchemy llscripteditorws.cpp sendCompiled ~L2464, fired by
    ALScriptWorkspace's onCompiled — the same local-compile pipeline B11
    accused): after compiling it re-fetches the prim's inventory "so that
    the object.update that follows says so" — but only `if (published && prim
    && result.success && !mPublishedObjectManager.hasInventoryRequestStart(
    prim->getID()))`. The in-world save flow issues its OWN inventory sync,
    so the guard trips and the refetch — and the update — never happens. The
    code's comment promises an update its own guard suppresses (bug or
    oversight in Alchemy). script.compiled payload (off-spec): {item_id,
    object_id, prim_id, script_id, success, diagnostics[], running}, no id
    (notification); script_id is the SUBSCRIPTION id (buildScriptSubscriptionId
    — stable across saves of the same item: 3 frames, 1 value), NOT the asset
    key (the two-id model still has no wire evidence). Sent via notifyAll —
    NO feature gating (any challenge-verified client receives it). slwatch
    workaround (built + tested 2026-11-26): consume script.compiled as "may
    have changed" → re-fetch + text-compare, plus one 8 s re-confirm (the sim
    upload can lag the viewer's local compile — this grid's lsltext uploads
    were timing out every 30 s all morning). Suggested report (Rye): in-world
    script saves suppress the object.update the code's own comment says
    follows; a client watching object.update only (per the spec) misses
    in-world script content changes on Alchemy.
  - B12 status update: today's attended in-world saves (notecard on both
    viewers; scripts on both — the 09:12–09:19Z window) produced ZERO new
    "failed to send" warnings on either viewer — the frame that failed last
    night is still unidentified.
- (2026-11-26, both viewers, Equestrian; UNATTENDED agent run while tapple was
  asleep — the slwatch live test T1–T5. Saves were driven over the editor WS
  via slsync `put`/`mv`/`rm`, which use the same viewer save path as the
  in-world editor (viewer→sim asset save); in-world UI saves were NOT
  exercised. Evidence: evidence/slwatch-wire-20261126T0130Z-9020-alchemy.log +
  -9021-official.log (full --trace frames), evidence/slwatch-snapshots/ (per-step
  item JSON + content sha256 + run logs). Scratch objects: two fresh empty
  2-prim "Object"s, one per viewer (Tapple Gao on 9020, PippinGao on 9021 —
  DIFFERENT objects, so the cross-viewer-save variant was N/A). All scratch
  items deleted afterwards; both objects back to empty.)
  - **T1 (does `object.update` fire on a content-only save): YES on BOTH
    viewers.** An update arrived within ~1–2 s of every successfully processed
    change — script content save, notecard content save, notecard rename,
    script add, script delete. The sim bumps the prim's inventory serial for
    external-editor (WS) saves; the viewer's reconcile (llpublishedobjectmgr
    serial dedup at ~L1217) then emits. Official: even a NO-OP re-save
    (byte-identical content) fires an update. Alchemy: a save whose local
    compile is REJECTED (B11) reaches neither the sim nor an update (no
    serial bump, no revision bump).
  - **T2 (does Alchemy `revision` move exactly on content saves): the field is
    an asset-WRITE sequence shared across ALL of a prim's items — per-prim or
    per-object (indistinguishable here; every write all night was on the root
    prim, whose child stayed empty) — not a per-item save counter.** Each item's value = the sequence number of its
    LAST asset write. The night's values form one consecutive sequence: note
    created #1, target #2, probe #3, min #4, min2 #5, note's first content
    save #6, note's second save #7, added created #8, lua created #9 — and
    each item KEEPS its own value in later frames while unrelated items
    consume the next numbers. Observed writes: item create, successful content
    save (one sequence number each). NO bump: rename, compile-rejected saves
    (B11), running-state toggles of scripts the sim never actually ran (min/
    min2 flipped running twice each; rev did not move). Whether a SUCCESSFUL
    start/stop write bumps it is UNRESOLVED — no script that actually ran had
    a revision to watch (LSL doesn't run on this grid; the one running Luau
    script's rev was its creation write). → slwatch decision table: closer to
    the "clean" row than "noisy", but not provably clean (running-state
    writes untested) ⇒ `revisionFastPath` LEFT OFF per the handoff's gate. The
    equality-skip (stored rev == wire rev ⇒ skip re-fetch) is sound regardless:
    the sequence is monotonic per item; a differing rev only ever costs one
    confirmatory re-fetch + text-compare.
  - **T3 (item_id stable across a–e): PASS on both viewers.** Same item_id
    across content saves, rename (name changes, id + content unchanged), add,
    delete. The item_id identity key holds.
  - **T4 anomalies:** (a) delete can emit a transient "resurrection" update —
    official delete window frame order: [without item] → [WITH item, stale,
    run=False] → [without item]; a client applying full inventory replacement
    must be idempotent by id (slwatch is; a single stale frame could flip a
    removed item back to present until the next frame). (b) `runtime.debug`
    owner_say "Hello, Avatar!" arrives attributed to the explored object with
    NULL item_id + empty name (region-level greeting — both scratch objects'
    child prims verified empty; Equestrian is a Linden test region; source
    not identified). (c) see B12 (a broadcast send FAILED on official).
  - Official items still transmit NO `revision` field (re-confirmed 2026-11-26
    across all frames); Alchemy transmits it on every item — matches the
    2026-11-22 finding.
  - ENVIRONMENT (likely grid-side, not a viewer bug): LSL scripts saved via WS
    do NOT run on this grid — item created as lsl2 (description records
    "lsl2 script") but wire `vm` settles to mono; the sim briefly marks new
    scripts running at create, then stops them; `start` dispatches but running
    stays false; zero `runtime.debug` output from them. Luau scripts DO run
    (`compiled: yes` on save on BOTH viewers; print output arrived via
    `runtime.debug` channel owner_say on both). Consequence: any in-world probe
    script on this grid must be Luau, and this grid's SLuau has NO `task`
    global (my `task.wait` faulted: "attempt to index nil with 'wait'").
  - **T5 (asset key vs item_id, the two-id curiosity): NOT RUN** — needs a
    RUNNING probe script; LSL doesn't run (above) and I did not find the
    SLuau inventory-enumeration API in the night. Now academic for slwatch
    (item_id stable + the revision counter answers the change question); left
    open as curiosity.
  - **slwatch consequences applied (handoff decision table):** T1 yes on both →
    the app's premise holds (watch `object.update`, re-fetch affected items).
    Official: no revision ⇒ re-fetch + text-compare on every update (the
    store's existing behaviour). Alchemy: T2 = shared asset-WRITE sequence
    (see T2 bullet above) ⇒ `revisionFastPath` LEFT at its default (off) per the
    handoff's gate — the equality-skip logic is sound either way; flipping is
    tapple's call (see Open questions).
- (2026-11-22 wire captures, both viewers; evidence/objects-wire-20261122T1758Z-*
  and the renamed earlier captures) inventory-tree shapes, drift and
  gotchas — modelled and test-pinned in src/slsync/models.py /
  tests/test_models.py, read with tools/trace.py:
  - `revision` (int, asset revision) is NOT in the spec: Alchemy 26.5.1
    sends it on EVERY item (scripts and notecards); official sends no
    revision at all (26.5.0 create-race capture and 26.5.1 object
    captures). Viewer-version-dependent, not item-type-dependent.
  - Script VM design (tapple 2026-11-22): subtype is the language
    (0=LSL, 1=Luau — the spec is correct, no bug). An LSL script may
    target any VM (lsl2/mono/luau — LSL on the Luau VM is legitimate;
    the subtype=0+vm=luau items are exactly that); a Luau script only
    luau. LEGACY scripts (asset data predating the Luau-era format)
    carry no vm field at all — vm absent ⇔ legacy, on both viewers
    (confirmed with the all-legacy "Dexter" test object on Alchemy:
    22/22 scripts, no vm; the no-vm scripts in mixed objects are always
    the older versions of each script). The official "all 4 script
    types" test object closes the rule: new-viewer LSL saves carry an
    EXPLICIT vm (lsl2/mono/luau) and Luau carries vm=luau — so absence
    is legacy data format, not an elided default.
  - `permissions.next_owner` (spec: required) is omitted in practice at
    object/prim/item level, state-dependently: the same prim with the
    same non-zero mask had it in the 17:21 Alchemy capture and not in
    the 17:58 one (tapple wore a complex attachment in between).
  - Avatars: while sitting on a published object the avatar appears as
    a child prim (no next_owner); with a worn complex attachment the
    attachment's items hang under the avatar link (full perms). On the
    official viewer the worn complex attachment is ALSO published as
    its own object ("Clover" the Irish Cob (Copyable), 86 items, 8 prims).
  - Unowned (copyable) objects report owner_id = NULL UUID — for a worn
    attachment this looks wrong, see bug-report item B9.
- (2026-11-22, both viewers) a sitting avatar is exported as a CHILD PRIM of
  the object it sits on — without `permissions.next_owner` — and an attachment
  worn while seated also appears as a child prim (the attachment's root object
  id + full inventory in linked_objects); standing does not clear it — the
  avatar + attachments still show as child prims on the next object.list
  (unlike ordinary link/unlink, which reflects immediately without
  republishing); the sat-on object's next_owner masks can also vanish from
  every prim without any user action — see bug-report item B8 (posted as
  item #9).
- `object.item.create` post-check **systematically races** the inventory sync and
  fails with "Item was not found in updated inventory" even though the item is
  created in-world → client workaround: diff inventories with retries (~20 s).
- `item.create`'s `text` param (notecards) is silently dropped by the sim-side cap
  handler → always create empty, then `object.content.save`.
- `object.content.save` on scripts can hang past its own 60 s timeout without any
  response (seen once on a worn attachment; later saves responded fine with
  `compiled: yes`) → client verifies by read-back on timeout.
- The viewer's local inventory view can go stale or transiently empty (e.g. during
  linkset changes, and right after item deletes — seen on BOTH viewers) → prefer
  name-based addressing; re-fetch before acting. (tapple 2026-11-19: object UUIDs
  are assigned once when instantiated from avatar inventory — attachments get a NEW
  uuid every login, which fully explains the attachment uuid churn.)
- Sim renames duplicate names ("ground-script" → "ground-script 1"); new LSL
  scripts are seeded with the default template; new notecards are empty (null asset).
- The avatar sitting on an object appears as a child prim in published linksets.
- (2026-11-19 protocol probes, official viewer) `runtime.debug` channels that
  actually arrive: `owner_say` (llOwnerSay) and `debug` (llSay DEBUG_CHANNEL).
  llSay(PUBLIC_CHANNEL) does NOT arrive — the protocol only exposes those two
  channels. Delivery follows CHAT OWNERSHIP: a message is relayed only by the
  viewer whose avatar receives the chat (llOwnerSay on Pippin's prim reached
  only PippinGao's viewer; tapple's Alchemy tail saw nothing) — cross-viewer
  capture needs a message addressed to that avatar.
- Luau runtime errors (`error("...")` in a .luau script): arrive as
  `runtime.error` with the short text in `error`, the FULL viewer-console text
  in `message` ("Object [script:name] Script run-time error\nlua_script:1: ..."),
  and lua_script frames in `stack`. The spec's ItemRef.language field is
  UNRELIABLE — it reported "lsl" for the Luau script (object.list correctly
  shows vm=luau); slsync detects Luau via the lua_script markers.
- Compile errors: PARTIALLY FIXED (2026-11-19). Inline diagnostics on `object.content.save`
  response now WORK — returns `compiled: no` with error messages for all error types:
  - Syntax errors → "ERROR line N: Syntax error"
  - Undefined variables → "ERROR line N: Name not defined within scope"
  - Wrong function names → "ERROR line N: Name not defined within scope"
  - Luau syntax → "Expected ')' (to close '(' at line N), got 'end'"
  
  This was previously broken (returned success:true with NO compiled field/diagnostics).
  HOWEVER, the `script.compiled` notification still does NOT arrive over the broadcast
  channel when compilation fails. So: inline diagnostics = fixed; notification = still
  missing.
  
  VM preservation test (2026-11-19): LSL scripts KEEP their intended VM after compile
  failure (tested lsl2, mono — both preserved). Luau scripts also preserve VM. The
  upstream issue about VM reset on compile failure appears to be FIXED or at least not
  reproducible in current testing.
- F1 test result (2026-11-19): `scripts start|stop` WORK — script output starts/stops
  as expected via tail. HOWEVER, `--wait-update` does NOT work: no `object.update`
  notification arrives for these operations, so we can't confirm the state change.
  Inventory re-fetch after a delay also doesn't reliably reflect the new state (stale
  view). For verification, rely on observing actual script output via tail.
  Spec context (full read 2026-11-19): set_running/reset responses are documented as
  "success means dispatched, not applied" with confirmation arriving only "if it
  arrives" as object.update — the missing update is a spec-sanctioned hedge, not
  clearly a bug; clients must poll (F5 step 5).
- (2026-11-19 evening, compile-error diagnosis; full handoff in FOLLOWUPS.md F4)
  Viewer A/B on `object.content.save` of a syntactically invalid script:
  - Alchemy 26.4.0.68225 (9020): inline `compiled: no` + diagnostics for BOTH
    bad LSL and bad Luau.
  - Official Release 26.5.0.42122621216 (9021): inline diagnostics for bad LUAU
    only; bad LSL → the save call gets NO response at all (client timeout; slsync
    falls back to read-back: "viewer did not confirm compilation", exit 0).
  - `script.compiled` broadcast notification never observed on either viewer,
    success or failure (raw-wire proof still pending — F4 step 2).
- **NEW BUG (suspected, official 26.5.0): `object.item.create` returned a
  pre-existing unrelated item as its result.** During a live test run the create
  response carried item_id/name of an existing item (test-official-good) while the
  genuinely new item (live-bad-luau-*) appeared in inventory; slsync's name filter
  was active, so the response itself was wrong. Correlates with a preceding hung
  bad-LSL save (dangling compile-wait); solo runs pass. Wire-capture repro
  pending (F7). Related: the documented "Item was not found in updated
  inventory" race and this wrong-id response are likely two faces of the same
  unreliable post-creation inventory check.
- slsync hardening (committed 2026-11-19; may be reworked by F5): `put
  --save-timeout`; create-race workaround
  name-filters candidates (`_is_sim_rename`) — the old code overwrote an UNRELATED
  item when the viewer's inventory snapshot was stale/empty (observed live, both
  viewers); pre-create snapshot guard rejects create responses referencing a
  pre-existing id. Live integration tests added (tests/test_live.py, `live`
  marker, skip-when-unavailable — not a hard gate per tapple).
- `commands run` machinery verified 2026-11-19 via viewer.camera.focus (official
  9021): dispatch ok, camera moved to the target prim (confirmed by tapple).
  Individual commands recompile_all / reset_all / save_back_to_contents / teleport
  remain untested — FOLLOWUPS F9–F12.
- Session-end gap list (2026-11-19 evening, from chat review):
  1. Official 26.5.0's log contains NO per-call RPC entries — only connection /
     handshake / buildAndSendPublish / launchVSCode lines (176 ScriptEditorWS lines
     for a busy session). Corrects our earlier "logs every editor-server event"
     note; server-side confirmation of timed-out responses is NOT possible from the
     log on this build. (Investigate whether the viewer has a more verbose logging
     option here — probably not.)
  2. RESOLVED (F15, 2026-11-19): `scripts list` → "no subscribed scripts" was
     CORRECT — subscription happens via explicit script.subscribe calls (spec),
     which slsync never makes. Live-sync is low priority; subscribe/unsubscribe
     recorded as documented non-goal in the spec-vs-surface note below.
- Spec-vs-surface diff (archived from FOLLOWUPS F15, 2026-11-19, full spec read):
  every spec method is present in slsync EXCEPT — script.subscribe (call) +
  script.unsubscribe (call AND viewer→extension notification): live-sync
  subscription; documented non-goal per Decisions #1/#2. And the language.* family
  (language.syntax.id / .syntax / .syntax.cache / .syntax.get calls + .syntax.change
  notification): editor syntax-highlighting support (keyword defs; Luau type/docs
  files for luau-lsp); likewise a non-goal, listed for completeness.
  viewer.* commands: spec lists exactly the 5 the runtime returns (recompile_all,
  reset_all, save_back_to_contents, camera.focus, teleport) — no hidden sixth.
  Reverse direction: system.getStats is in slsync but NOT in the public spec (B4).
  Side notes: session.py advertises live_sync:true though we never subscribe
  (harmless; revisit with F17); object.list is the ONLY inventory read primitive
  (no named-item-collection fetch) — closes F5 step 4's revisit condition;
  script.compiled is spec-defined but routed only to subscribed connections, so its
  absence for slsync is by design (see F4 + ARCHITECTURE gotcha #3).
- (tapple, 2026-11-18) The worn-attachment inventory divergence is probably NOT
  caused by the ~646-item count per se: the SL viewer has historically been bad at
  displaying prim inventories with hundreds of items (old UDP-era bug: queued
  inventory requests whose delay grew exponentially as the session aged, waits
  reaching hours; improved after the switch to HTTP/CAP-based prim inventory —
  ~2 years before the websocket existed). Precedent that the viewer's local
  prim-inventory view can simply be unreliable. Candidate workarounds for a
  reliable inventory channel:
  1. **In-prim script as second channel** (tapple-approved scratch-script use, see
     Decisions #4): a script can list/delete inventory and show perms/types more
     reliably than the viewer; could serve paged JSON over llHttpRequest (LSL or
     SLua). Luau allows 32 KB HTTP replies vs LSL's 16 KB. Region requirement
     partially verified 2026-11-19: websocket works fine in a luau-enabled region
     (Equestrian); non-lua behaviour untested and moot — all regions go luau
     within ~3 months.
  2. Fix the viewer's websocket/inventory code ourselves.
  3. Ask Rye (Alchemy author) — tapple is in regular contact with him.
  4. An MCP-style buffer could capture notifications that arrive while no agent is
     watching (see "Design notes: tail for agents" below).
- (tapple 2026-11-19, pro-MCP argument for the record) separate CLI connections
  each see only their OWN request/response pairs; broadcasts reach everyone.
  A single persistent MCP connection would have full protocol visibility —
  including the viewer's responses to sibling calls — in one place. Weigh this
  against the CLI-only decision (Decisions #2) if debugging needs grow.
- Chat-ownership routing CONFIRMED by tapple 2026-11-19 evening: her manual
  `slsync tail` (no --url, i.e. default 9020) showed no output from Pippin's
  published prim — she had assumed 9020 was Pippin's port; retrying against the
  right viewer worked. Practical rule: to see a prim's script output, tail the
  viewer whose AVATAR owns/receives that prim's chat.
- getStats nuance (2026-11-19): the official viewer's own log shows exactly ONE
  "global" method registered at server start (`Registered global method:
  system.getStats`); all other methods appear per-connection. So
  `global_method_count: 1` may be correct-as-designed — phrase any report as a
  semantics question, not a violation.
- (2026-11-21, both viewers 26.5.1; transcripts in evidence/repro-compile-20261121-*)
  Final compile-error A/B for the bug report: Alchemy 26.5.1.68594 CONFORMS on
  all 5 cases (inline diagnostics, full message text). Official
  26.5.1.44155260796: bad LSL (syntax AND semantic) → NO response, verified
  past the spec's 60 s budget (75 s save timeout, still nothing, no -32001;
  content verified stored via read-back); bad Luau → NON-DETERMINISTIC: inline
  diagnostics once (message corrupted — empty expected-token field carries a
  NUL byte on the wire, bash "ignored null byte in input"), then 4/4 hangs.
  Rewritten bug-report item #4 is in the "Viewer bug report notes" section.
- (2026-11-21, Alchemy 26.5.1.68594, 9020) `put` of a new script failed with
  `-32602 "Item not found in prim inventory"` — NEW wording; the documented
  create race was "Item was not found in updated inventory". The item WAS
  created (verified in object.list ~5 s later) but put aborted, leaving it
  with default template content. Ambiguous which call produced the error:
  (a) create's post-creation check with reworded message — slsync's
  diff-based workaround catches ANY create error, so it would have polled ~20
  s and missed a stale view that recovered afterwards; or (b) content.save
  looking the item up in a stale inventory view (save errors other than
  -32001 are re-raised immediately). If it recurs, time the command to
  disambiguate. F5's reconciliation work should absorb this wording. Also
  observed same run: the sim TRUNCATES long item names (a 69-char name came
  back 63 chars; put's rename detection surfaced it).

## Viewer bug report notes (master copy until posted; started 2026-11-18)

Viewer under test: Alchemy Test v26.4.0.68225. Comparison: official SL viewer
Release v26.5.0.42122621216. Log format per finding: date — method/call —
expected vs actual — repro steps.

**Status (posted 2026-11-19):**
- Official viewer report: POSTED by tapple —
  https://feedback.secondlife.com/slua-alpha/p/bugs-with-the-lua-plugin-websocket
  She merged the shared-bug items in and rewrote for readability. Her item 6 =
  the Explore-in-IDE publish conditions (B1 resolution); #7 (getStats counters /
  global_method_count semantics) was posted later with prose compaction. Draft
  item #8 (multi-select "only first processed") was NOT posted — tapple disputed
  it and the source confirms her side (button disabled for multi-root selections);
  see FOLLOWUPS.md F3. Item #9 (sitting avatar exported as a child prim of the
  sat-on object — B8, confirmed in all viewers) posted 2026-11-22.
- Alchemy report: SENT to Rye (trimmed form: B2 + B6 + confirmed-working list +
  pointer to this repo; shared bugs referenced via the official report link).

Original item inventory for reference — Alchemy-specific: **B2**, **B6**.
Shared/by-design context: B1 resolution (silent no-op UX), B3/B4 (ask semantics).
Official items: port-in-use crash, ping `timestamp` int32 truncation (B5), ping
`server_time` INT32_MIN (B3), silent compile errors, ItemRef.language wrong for
Luau. The "Stop Exploring" label is NOT a bug on official — do not include it there.

### Item #4 rewrite (2026-11-21, official 26.5.1 — ready for tapple to review + post)

Replace the posted item #4 ("Compile errors return no result on the
websocket ... returns success: true with no compiled field and no
diagnostics, and no script.compiled notification arrives") with:

**4. object.content.save gives no result for failed LSL compiles (no response, no error); failed Luau compiles are non-deterministic and can carry corrupted diagnostics**

The protocol spec (external-editor-json-rpc.md) says compile diagnostics come back INLINE in the object.content.save response (compiled: false + diagnostics), and that scripts are allowed 60 seconds for upload and compilation, with exceeding that failing the call with -32001. A failed compile therefore has exactly two spec-compliant outcomes: inline diagnostics, or -32001 within 60 s.

Official viewer, LSL scripts that fail to compile: the save call gets NO response at all — not inline diagnostics, not -32001, nothing. Verified on Release 26.5.1.44155260796 with a 75 s client timeout (still no response, i.e. beyond the spec's 60 s budget with no result and no error; also reproduced on 26.5.0.42122621216, 2026-11-19, past 75 s). The content IS stored: an object.content.get read-back after the timeout returns exactly what was uploaded, so the compile-wait is simply left dangling. Both syntax errors and semantic errors (undefined variable) hang; good scripts respond normally (compiled: true).

Official viewer, Luau scripts that fail to compile: non-deterministic. In one round (2026-11-21 ~12:25 UTC) the same script that then hung repeatedly returned inline diagnostics — but the diagnostic message was corrupted: the expected-token field was empty and carried a NUL byte on the wire (rendered as "ERROR line 3:  (to close '(' at line 2), got 'end'" — note the double space; capturing the client output in bash warns "ignored null byte in input"). Minutes later the same script on the same viewer hung 4/4 with no response.

A/B, 2026-11-21, same scripts, same region (Equestrian): Alchemy Test 26.5.1.68594 — good LSL: compiled true; bad LSL (syntax): compiled false + "ERROR line 3: Syntax error"; bad LSL (semantic): compiled false + "ERROR line 3: Name not defined within scope"; good Luau: compiled true; bad Luau: compiled false + "ERROR line 3: Expected ')' (to close '(' at line 2), got 'end'". Official Release 26.5.1.44155260796 — good LSL: compiled true; bad LSL (syntax): NO response (75 s budget exceeded, no -32001); bad LSL (semantic): NO response; good Luau: compiled true; bad Luau: NO response, or the corrupted inline diagnostics described above. (Alchemy is shown as the spec-conformant reference behaviour; the deviation is the official viewer's.)

Note: the script.compiled broadcast is routed only to subscribed editor connections per spec and is not part of this item; the object-explorer path gets compile feedback inline in the content.save response, which is where the deviation is. The original draft of this item (success: true with no compiled field, missing script.compiled notification) was superseded by this testing.

Repro: tools/repro_compile_errors.sh in the linked repo — five cases (good/bad LSL x2, good/bad Luau), unique item names, per-case CONFORMS/DEVIATION verdicts vs the spec, self-cleanup of its test items; needs one explored scratch object.

### B1. "Explore in IDE" → objects never appear in `object.list` (2026-11-19)

**RESOLVED — not a bug: by-design behaviour, identical in both viewers.**

Root cause found in source (`llpanelcontents.cpp::onClickPublish`, same code in
`~/cabbage/secondlife/viewer` [official] and `~/cabbage/secondlife/NewAlchemy`
[Alchemy]):

```cpp
if (server->getConnectionCount())   // a websocket CLIENT is connected
    → toggle publish directly       // works without VS Code
else                                // no client connected
    → launchVSCode(object_id)       // opens vscode://lindenlab.sl-vscode-plugin/connect?port=…&object=…
```

The button presses failed because BOTH preconditions were unmet:
1. **No websocket client was connected** at press time (slsync not running)
   → handler took the launchVSCode branch.
2. **VS Code is not installed** (`code` not on PATH; Alchemy's ExternalEditor
   setting points to missing `/usr/share/code/code`) → launch failed.

Viewer logs prove it (both viewers, every button press):
```
WARNING LLProcess::launch : Could not locate 'code' on PATH -- launch will likely fail
WARNING ScriptEditorWS launchVSCode : Failed to launch VS Code. …
```
…and ZERO `buildAndSendPublish` entries for any button press (only for our
protocol probes).

- Why objects appeared in `object.list` on 2026-11-17: almost certainly our
  protocol `objects explore` calls (which publish regardless of connections),
  conflated with the button in the notes. (Tapple's correct objection: slsync
  CLI connections last <1 s, so "happened to be connected at press time" is
  unlikely; a long-running `slsync tail` would have been needed — and Nov-17
  logs are rotated, so unverifiable.)
- The official viewer's "Stop Exploring" label tapple saw was CORRECT state
  reflection: after our protocol probe published her prims (08:21Z), the panel
  refresh synced toggle state from `isObjectPublished()` = true. Not a bug.
- The button handler uses `getFirstRootObject()`, but for multi-root selections
  the button is DISABLED (`new_button_enabled` requires single_root), so it can
  only ever act on a single-root selection. (An earlier note claiming "select 4
  prims and click → only one processed" was wrong — tapple correctly disputed it;
  see FOLLOWUPS.md F3 for the remaining verification.)
- UX issues worth flagging to Rye (both viewers): silent failure when the
  external editor can't launch (log-only warning); no indication which mode
  (direct-publish vs launch-editor) applies; multi-select ignored.

**How to make the button work on this machine:**
1. Keep a websocket client connected — e.g. background `slsync tail`
   (persistent connection; also tapple's planned agent workflow), OR
2. Install VS Code so `code` is on PATH (+ sl-vscode-plugin).
   (Tapple has VSCodium, but it provides `codium`, not `code` — and she does
   NOT want the VS-Code path anyway: prior experience with sl-vscode-plugin
   was poor due to its workspace handling, though its sync client itself is
   fine — that's the part slsync studied/copied. The connected-client route
   via slsync is the preferred usage.)

#### LIVE VERIFICATION (2026-11-19 ~11:32Z) — button works with a connected client

Setup: unpublished b8af6575 from 9021 and e5f103bb from 9020; started two
persistent `slsync tail` listeners (one per viewer). Tapple pressed Explore in
IDE on each target prim, no VS Code involved:
- **11:32:04Z — official 9021: b8af6575 appeared** (tail saw its object event
  at 11:32:02Z)
- **11:32:29Z — Alchemy 9020: e5f103bb appeared** (tail saw its object event
  at 11:32:27Z)

Conclusion: the button's direct-publish branch works on BOTH viewers. B1 is
fully closed as a bug; the only remaining gripe for Rye is the silent-failure
UX. Side findings: Alchemy did NOT drop published objects this time — all 4
stayed listed 3+ h (the 2026-11-18 gObjectList-drop symptom did not reproduce);
and `object.request` via protocol works perfectly on both viewers for all 4
UUIDs including non-owned prims (2×2 matrix, ~07:45Z — ownership irrelevant).

### B2. Handshake reports empty agent identity despite logged-in avatar (2026-11-19)
- `session.handshake` response: `agent_id: ""`, `agent_name: ""` while tapple's
  avatar is logged into a region (Alchemy). Official SL viewer returned real
  values in the same scenario.
- A/B 2026-11-19, both avatars in Equestrian (luau region): official reports
  `agent_name: "PippinGao"` + UUID; Alchemy still empty → luau-region hypothesis
  ruled out; this is an Alchemy-specific bug.
- **FIXED in Alchemy Test 26.5.1.68594 (observed 2026-11-21):** handshake on
  9020 now reports the real avatar (`agent_name` + `agent_id`) — part of the
  batch Rye fixed in the 26.5.1 update.

### B3. `system.ping` response `server_time` = -2147483648 (INT32_MIN) (2026-11-19)
- Every ping: `"server_time": -2147483648` — exact int32 min, looks like an
  uninitialised/failed 32-bit read.
- The server clearly knows its own time: `system.getStats.uptime` advanced
  correctly between calls (07:01:58Z → 07:04:38Z), so not a clock issue.
  (Side note: that field is named "uptime" but reports current server time.)
- **A/B (2026-11-19): the official viewer returns the SAME -2147483648** — common
  to both viewers (unimplemented field?), not Alchemy-specific.
- Context (tapple): the viewer UI displays server time in PST; protocol timestamp
  fields are UTC ISO-8601 with Z — whether the protocol conveys timezone at all is
  unknown.

### B4. `system.getStats` counters stuck at zero (2026-11-19, possibly by design)
- After ~8 successful calls across 2 connections, `total_requests_handled: 0`
  and `total_notifications_sent: 0` (each connection's `session.ok` notification
  alone should make the latter ≥ 2 if it counts notifications).
- Same response: `global_method_count: 1` despite many advertised methods.
- **A/B (2026-11-19): official viewer returns identical counters** — common to
  both viewers, not Alchemy-specific. getStats is undocumented; please clarify
  expected semantics for Rye.

### B5. Official viewer truncates ping `timestamp` echo to signed int32 (2026-11-19)
- Spec: `timestamp` = "The original timestamp from the request, echoed by the
  editor server." We send a ms epoch (~1.795e12).
- Official (9021): echo came back as `-222971890` — exactly our value mod 2^32
  interpreted as signed int32 (verified against the send time). Any real ms epoch
  overflows int32, so the official echo is always negative.
- Alchemy (9020): echoes correctly as a 64-bit double (`1795071878704.0`).

### B6. Alchemy: publish button's toggle state shows only as greyed colour; label never swaps (2026-11-19)
- After a successful publish (client-connected path, see B1 verification), the
  button's TOGGLE STATE is applied — pressed/dark-grey look (visible after
  re-selecting the prim) — but its LABEL stays "Explore in IDE" and never swaps
  to "Stop Exploring" as on the official viewer. The pressed colour is also
  dark grey, unlike the bright blue used by other active toggle buttons in the
  UI (tapple: purely a style/label bug).
- Repro: with a websocket client connected (e.g. `slsync tail`), press Explore
  in IDE on an editable prim → object publishes (verify via `objects list`) but
  button text unchanged; re-selecting the prim reveals the pressed look.
- Code pointer for Rye's agent: XUI defines `label_selected="Stop Exploring"`
  (floater_tools.xml, `name="button publish"`, is_toggle=true), and
  llpanelcontents.cpp `getState()` does
  `mPublishButton->setToggleState(server && server->isObjectPublished(...))` —
  but Alchemy additionally overwrites the base label on every refresh via
  `mPublishButton->setLabel(getString(ide ? "ide_label" : "studio_label"))`
  (official has no such setLabel call); that apparently suppresses the
  selected-label swap and/or the active-colour styling.

### B7. Publish button toggle state desynced after silent launch-editor failures — "Stop Exploring" ×2 before "Explore in IDE" becomes available (official 26.5.1, 2026-11-21)
- Official Release 26.5.1.44155260796 (9021, PippinGao). Full timeline (viewer log + slsync tail):
  - 10:24:45–10:28:17Z: SEVEN "Explore in IDE" clicks with no websocket client connected; each took the launch-editor path and silently failed (log: "Could not locate 'code' on PATH" + "launchVSCode : Failed to launch VS Code"); nothing published. Clicks spanned Pippin's new prim ("Object" [a8c5a206-3638-b143-b497-074364305415]) and Tapple's prim (cross-ownership; they hold edit perms on each other's objects).
  - 11:26:12Z: slsync tail connects (client present → button takes the direct-publish path).
  - 12:29:49Z publish → 12:29:51Z unpublish (user) → 12:29:52Z publish (tail broadcasts; the log shows the two buildAndSendPublish entries but NO unpublish line — minor logging gap, note in report).
- User experience (tapple): with the client connected, the button showed "Stop Exploring" for an object that had never been published (objects list was empty). She had to click "Stop Exploring" twice before the "Explore in IDE" option became available; the final click then published. Net: 3 clicks to publish one object, with a spurious publish/unpublish pair, after 7 silent-failure clicks.
- Mechanism (to confirm): a click that takes the launch-editor path flips/leaves the button's toggle state WITHOUT reconciling to the actual publish state (the launch fails, so no publish happens and nothing refreshes the state). Later client-connected clicks then toggle the real server-side state from the desynced label: "Stop Exploring" click #1 actually PUBLISHED, #2 unpublished and the label finally read "Explore in IDE". Alternative (indistinguishable from the log, which records only server-side actions): the label failed to swap after the 12:29:49Z publish (B6-family, though B6 was Alchemy-specific). Ask tapple which label she saw at each step.
- On 2026-11-19 the button worked on the first press on official 26.5.0 with a client connected (B1 live verification) — suspected 26.5.1 regression, or a state path not previously exercised.
- Alchemy 26.5.1.68594, same session: three analogous pre-client failed clicks (10:24:16Z, 10:28:34Z, 10:28:37Z) but a clean single-click publish at 12:29:43Z — either flip parity happened to land right or state got reconciled; ask tapple what label 9020 showed.
- Code pointers (both viewers): llpanelcontents.cpp onClickPublish / getState (`mPublishButton->setToggleState(server && server->isObjectPublished(...))`); floater_tools.xml `name="button publish"`, is_toggle=true, label_selected="Stop Exploring".
- Bug-report consequence: item #4's repro step (press Explore in IDE with a client connected) can misbehave on 26.5.1 — the posted repro steps should use protocol-based exploration (object.request over the editor websocket) or note this quirk.

### B8. Sitting avatar appears as a child prim of the sat-on object (no `permissions.next_owner`); attachment worn while seated also a child prim; phantoms persist in `object.list` after standing (official 26.5.1 + Alchemy 26.5.1, 2026-11-22)
- Scope correction (2026-11-22, tapple): NOT Alchemy-specific — confirmed in
  ALL viewers (official 26.5.1 + Alchemy 26.5.1) by additional live testing;
  posted 2026-11-22 as item #9 in the official report (feedback.secondlife.com
  thread at the top of this section). Posted text, verbatim:
  - **9. If an object is published while an avatar is sitting on it, the avatar shows up as a child prim**
  - Seated avatars should probably not be published over the script websocket. Additionally, seated avatars have additional bugs in how they are exported:
    - Seated avatars are exported with missing `permissions.next_owner`
    - If the avatar adds an attachment while seated, that attachment also shows up as a child prim of the prim they are sitting on (**Very incorrect**)
    - If the avatar stands up, they and their attachments are still shown as child prims on the next `object.list`. This is in contrast with normal child prim linking and unlinking, which is reflected immediately on the next 'object.list' without republishing
- Setup (wire captures below are Alchemy 9020): tapple's avatar sits on the
  published "Aureus Starchaser" linkset (9020, 9 child prims) and then wears a
  complex attachment ("Boarish" the Ancient Forest Spirit — its own
  5-prim/114-item linkset).
- Wire evidence (object.list via slsync --trace; the on-file captures are all
  Alchemy 9020 — the official-viewer repro is from live testing, no official
  wire log salvaged yet):
  - evidence/linkset-wire-20261122T1721Z-9020-alchemy.log (before wearing): 9 child prims; object and every prim carry permissions.next_owner; the sitting avatar is present as "Link #10" (0 items, owner mask only).
  - evidence/objects-wire-20261122T1758Z-9020-alchemy.log (after wearing): 11 child prims — the attachment's ROOT OBJECT (id 134516b4-d6b1-2bde-18be-ca3835954ef5, exactly its later standalone-published object id) appears as "Link #11" carrying the attachment's FULL 114-item inventory and full perms; plus a spurious "Link #12" (1 item). next_owner is DROPPED from the object and from every prim that carried it an hour earlier (same prim ids, same non-zero owner masks).
  - evidence/objects-wire-20261122T1824Z-9020-alchemy.log (attachment ALSO published standalone): the attachment is visible both standalone AND still as Aureus's "Link #11"; "Link #12" gone (10 prims). next_owner still absent.
- tapple made NO changes to Aureus between captures; the prim-count churn (9→11→10) and the next_owner loss are not explained by any world action. Her assessment: attachments are not child prims of the sat-on object (only the avatar is), so the attachment in linked_objects is definitely wrong.
- Revised analysis (2026-11-22): with the official-viewer repro, the earlier
  "suspect Alchemy mishandles the sitting avatar" is superseded — this is
  SHARED sitting-state export behaviour in both viewers. The full set of
  deviations: (1) sitting exports the avatar as a child prim of the sat-on
  object — it probably should not be published over the script websocket at
  all; (2) the seated avatar is exported without permissions.next_owner;
  (3) an attachment added while seated is exported as a child prim of the
  sat-on prim (attachment's root object id + full inventory in
  linked_objects — definitely wrong); (4) standing up does NOT reconcile —
  the avatar and its attachments still show as child prims on the next
  object.list, in contrast to ordinary link/unlink which reflects immediately
  without republishing. Whether/when the phantom entries eventually clear
  after standing is untested. The 17:21→17:58 loss of next_owner from the
  sat-on object's own prims (same prim ids/masks, no world action) is a
  further state corruption in the same seated state; mechanism not pinned
  down.
- Consequence for slsync: while an avatar sits on a published object (with
  attachments) — and, per the stand-up test, at least on the object.list
  fetched immediately after it stands up — the engine's per-prim cache for
  that object can contain a phantom child prim whose "inventory" is really
  the attachment's — reconciliation predicates should not trust link
  membership in this state.

### B9. Published attachment reports owner_id = NULL UUID (official 26.5.1 + Alchemy 26.5.1, 2026-11-22)
- Setup: tapple's worn complex attachment ("Clover" the Irish Cob (Copyable) — Pippin's attachment) is published from the official viewer (9021).
- Wire evidence (evidence/objects-wire-20261122T1758Z-9021-official.log): object.list returns the attachment as a published object with owner_id = 00000000-0000-0000-0000-000000000000 (NULL UUID) while tapple's owned objects in the same response carry her avatar uuid. tapple: it is her attachment — owner should be the avatar's key, not NULL.
- Caveat: her OTHER worn attachment ("Boarish") published from Alchemy (9020) also shows NULL owner_id (evidence/objects-wire-20261122T1824Z-9020-alchemy.log) — so either both viewers share the behaviour or the two attachments differ in ownership state. OPEN: what owner_id SHOULD a worn attachment's published object carry (wearing avatar's key? original owner's key? NULL because copies have no owner?) — settle before posting.

### B10. Official: handshake challenge secret is also in the challenge FILE NAME — challenge is completable over the wire without reading any file (official 26.5.1, found 2026-11-24)
- Mechanism: `generateChallenge()` (viewer/indra/newview/llscripteditorws.cpp ~L2930) writes `mChallenge` to `tmpdir + "sl_script_challenge_" + mChallenge.asString() + ".tmp"` — the file is NAMED after its own contents. Validation (~L2874) compares `challenge_response` against `mChallenge`. So any client that can receive the handshake (i.e. any client that can reach the port) can extract the "secret" from the file name and complete the handshake without reading a single local file. The challenge's apparent purpose (prove the client runs where the viewer does) is voided for the official viewer.
- Alchemy already fixed this: `writeChallenge()` (NewAlchemy/indra/newview/llscripteditorws.cpp ~L2992) uses a SEPARATE `LLUUID::generateNewID()` for the file name; the secret exists only in the file contents. (Also: Alchemy gates the challenge on the token/ACL machinery Windows-only; on Linux the file is world-readable in tmpdir, but the name fix is the load-bearing part.)
- Found while scoping `slwatch` (~/cabbage/secondlife/slwatch, a browser-based read-only diff viewer — browsers cannot read the challenge file). slwatch deliberately does NOT rely on the name leak: it uses one manual `cat <path>` + paste flow for both viewers, so it keeps working if/when the official viewer patches this (see slwatch/HANDOFF.md, decisions 6–7 and the challenge section).
- **Impact refinement (2026-11-24 — tapple posted a refined version as report item 10).** Bind: the server address comes from the setting `ExternalWebsocketSyncLocal` — settings.xml default `1` (true) ⇒ binds 127.0.0.1 only (llwebsocketmgr.cpp: `listen("127.0.0.1")` vs `listen(port)` for all interfaces). So by default only LOCAL clients can connect: any local program, or JavaScript running in a browser tab on that machine (an https page cannot open a `ws://` connection at all — mixed content — so the browser vector is non-https pages / local files). Post-handshake such a client acts as the logged-in avatar with the full editor API: read any explored notecard with NO permission at all (`object.content.get`), read script source where the avatar has copy+modify, call `object.request` to start exploring ANY object the avatar can modify (no in-world click needed), then save/create/delete/modify its scripts+notecards (modify perm), and run viewer commands with no documented per-object permission: `viewer.teleport` (moves the avatar), `viewer.camera.focus`, `viewer.script.reset_all`, `viewer.script.recompile_all`, `viewer.object.save_back_to_contents` (`command.execute`). Accurate impact statement: any local client (e.g. a malicious script on a page viewed on the machine) can read/alter the avatar's own modifiable in-world content and even teleport the avatar — NOT "any prim" (permission-gated) and NOT LAN-wide by default.
- Suggested report: for Linden (official) — the challenge file name embeds the challenge secret, making the handshake challenge bypassable by any client that can reach the port (local by default; the check is then purely decorative). Alchemy's object_publish fork already uses a random file name for exactly this reason. Severity: medium (full editor API + viewer commands against the logged-in avatar's modifiable objects from any local client).

### B11. Alchemy: LSL script saves via the editor WS ALWAYS fail local compile ("Syntax error") — even `default { }` (Alchemy Test 26.5.1.68594, 2026-11-26) — **REFUTED 2026-11-26 (attended)**
- **REFUTED (tapple, 2026-11-26 morning): `default { }` is NOT valid LSL** —
  "states must have at least 1 event handler"; the compiler grammar agrees
  (NewAlchemy indra/lscript/lscript_compile/indra.y: `state_body :
  event | event state_body` — ≥1 event required). A definitely-valid LSL
  script (default-template shape, `state_entry { llOwnerSay(...) }`) saved
  over the SAME Alchemy WS now returns `compiled: yes` — Alchemy's LSL
  compile path is NOT broken. The overnight agent (unfamiliar with LSL) tested
  invalid scripts and misread the CORRECT syntax rejections as a viewer bug.
  Do not post the suggested report below. The `default { }` check via the
  OFFICIAL WS was inconclusive (sim returned an upload failure — tapple's
  "script failed to upload" popup — a sim-side error/overload signal on this
  flaky grid, not a compile verdict).
- Repro: `slsync put` of ANY LSL script over `object.content.save` (even a 3-line `default { }`; default vm, `--vm lsl2`, or re-saves) → response `compiled: no` with `ERROR line N: Syntax error` (N ≈ an opening-brace / late line, not the real culprit). Notecard saves unaffected. Luau saves on the SAME viewer compile cleanly (`compiled: yes`). The official viewer (26.5.1.44155260796) uploads the identical content with no such error (its save path uploads raw content to the region; the sim reports compile — see below).
- Downstream effects (wire-observed, 2026-11-26): the rejected save produces NO inventory-serial bump → no `object.update`, no `revision` bump; the item keeps `vm: mono` on the wire despite `vm: lsl2` requested at create (the item `description` still records "lsl2 script" from creation); the scripts never run (see live-testing findings 2026-11-26, ENVIRONMENT).
- Open item (read-back ambiguity): `object.content.get` after a rejected save returns the sent text — cannot distinguish viewer-local cache from the sim asset; the wire revision suggests the asset was never written.
- Not the preprocessor: `ALScriptPreprocEnabled` defaults false and is unset in tapple's config; `ALPreprocessor::wanted()` is No for plain directive-free LSL, so the text goes up as written. The failure is in Alchemy's workspace compile step itself.
- Source paths (2026-11-26 read): Alchemy saveScript (NewAlchemy/indra/newview/llscripteditorws.cpp ~L1824) → ALScriptWorkspace::save (local compile + envelope) — Alchemy-only pipeline. Official saveScript (viewer/indra/newview/llscripteditorws.cpp ~L1696) → `LLScriptAssetUpload` to the region's UpdateScriptTask capability, sim-side compile verdict — no local compile.
- Suggested report: for Alchemy (Rye) — LSL (mono/lsl2) compile path in the 26.5.1.68594 test build rejects all LSL sources with a spurious "Syntax error"; Luau path works. Possibly a broken/missing LSL builtin load in the workspace (cf. ALLSLOptimizer "needs the builtins loaded").

### B12. Viewer WS server drops a notification: "script_editor_server failed to send message: A payload contained invalid data" (official 26.5.1, 2026-11-26)
- Official viewer log (SecondLife.log, 2026-11-26T00:16:57Z, libwebsockets warning from LLWebsocketMgr::sendMessageTo, indra/corehttp/llwebsocketmgr.cpp:545): while my capture client was connected, at least one broadcast notification FAILED to send to a client with that message. The frame never reached the affected client (my 9021 --trace capture is missing whatever it was; the sibling persistent tail's output was in a terminal I could not read unattended).
- Suspect payloads in the window: the multi-line `runtime.error` of a faulting Luau script (stack traces) and the phantom `runtime.debug` owner_say "Hello, Avatar!" frame (NULL item id). If a payload carries non-UTF-8 bytes (e.g. legacy script print output), a libwebsockets text send fails and the notification is silently dropped for that client — the other clients still receive it (broadcast is per-client).
- MECHANISM FOUND (2026-11-26, attended): official is WebSocket++/0.8.2
  (Server header); the message is websocketpp processors/hybi13.hpp
  prepare_data_frame: sending a TEXT frame whose payload fails
  `utf8_validator::validate` → `error::invalid_payload` ("A payload contained
  invalid data") → sendMessageTo logs and DROPS the notification for that
  client. A frame is lost iff its serialized JSON contains non-UTF-8 bytes.
- RE-TRIGGER ATTEMPTED (2026-11-26, attended; tapple's probe scripts on BOTH
  viewers — Luau `print("\xff")` + its base64 twin, LSL
  `llOwnerSay(llBase64ToString("/w=="))`; reset to re-fire): the raw 0xFF
  byte is sanitized to "?" BEFORE the editor WS on BOTH viewers (tapple's
  in-world chat window shows "?" too; the script-IO contract is UTF-8 except
  http) → zero raw 0xFF bytes on the wire in either viewer's trace, all
  frames delivered, zero new warnings ⇒ last night's failures were NOT
  script output.
- OPEN (narrowed): identify the payload that actually carried non-UTF-8
  bytes. Last night's 6 failures (23:47:40Z, 00:00:01Z, 00:02:19Z,
  00:04:46Z, 00:06:48Z, 00:16:57Z; official) each IMMEDIATELY FOLLOWED an
  IN-WORLD lsltext asset upload (logPreparedUpload, empty name/desc) +
  ReplyTaskInventory refetch of the scratch object — tapple's in-world setup
  saves (≈2-min cadence). Needs one attended session doing in-world saves
  with tails capturing to FILES + watching the log; diff who received what.
  The slwatch in-world notecard-edit confirmation doubles as the trigger if
  it recurs.
- Suggested report: for Linden — editor-server notification send can fail ("payload contained invalid data"); identify the frame and sanitize (or explicitly drop) so one bad payload cannot lose notifications per-client.

### B13. Editor WS `object.content.get` errors on name-only notecards (Alchemy 26.5.1.68594, 2026-11-27)
- Notecards that are name-only inventory entries with no asset attached (tapple's IMA cards are like this by design) make `object.content.get` return `-32602 Invalid params: Asset not found`. Expected: empty content — the viewer UI opens the same notecard as an empty text document (tapple).
- Repro: `slsync get "<obj>:IMA:Quad,Ungulate,Deer,FSpirit"` (all three IMA cards in the TPDeer updater fail identically; tapple: IMA cards in general are name-only); `slsync ls` shows the items normally.
- In-world LSL scripts also fail to read these notecards for the same reason (tapple, pre-existing).
- slsync workaround in place (2026-11-27): `get` and `tools/pull-inventory.py` treat that specific error as empty content for items present in the live inventory (a `name_only` note/JSON key is emitted).
- Suggested report: for Linden/Rye — `content.get` should return empty content for name-only notecards instead of -32602, matching the viewer UI.

### B14. Prim descriptions are never published — `object.publish` sends `link_description: ""` for every child prim, and the values arrive minutes later as a burst of one `object.update` per prim (Alchemy Test 26.5.1.68678 + official 26.5.1, 2026-11-30)
- Both viewers. Objects: "Teegle Mini Donkey Gesture HUD v.1.6" (133 prims, 132 with descriptions) and "Teegle Horse HUD" (254 prims, 250). The descriptions are CONFIGURATION — typed into the Build floater by tapple and read back by the objects' scripts; there is no other per-prim field to keep configuration in. Nothing in those objects' scripts writes them.
- `object.publish` reports `link_description: ""` for EVERY child (132/132, 253/253), and `object.list` returns the same `""` for minutes afterwards. Expected: the values the viewer itself displays in the Build floater.
- The real values arrive later, not in a publish or a list reply, as a BURST of `object.update` notifications carrying one prim each (`changes.linked_objects.modified[]` with `link_id` + `link_description`): 134 frames on Alchemy, 251 on official, all inside ~15 ms. Editing ONE description appears to trigger the whole set — one edit produced the full burst plus one final frame carrying the edited text (`"maneAlphaL,maneAlphaR,xx"`).
- Repro: 1. take a linkset whose child prims have non-empty descriptions; 2. connect an editor-WS client; 3. select the ROOT and press Explore in IDE; 4. read `object.publish`, then call `object.list`. Capture with `slsync --trace tail` to see the burst.
- Impact: any client that caches the published state (the VS Code extension's virtual filesystem, slwatch) baselines on wrong data and then cannot distinguish "the viewer is catching up" from "the user edited 130 prims". One hand edit costs N notification frames, N = linkset size. This is the first editor-WS bug that breaks tapple's workflow rather than merely annoying it.
- Suggested report: for Linden/Rye — populate `link_description` in `object.publish` and `object.list` from the same source the Build floater shows, and make the per-prim description reconcile emit only the prims that actually changed since publication instead of the entire linkset.
- slwatch workaround (2026-12-01): a full-tree arrival IS the prim-metadata baseline and is never diffed against the previous one — `../slwatch/docs/adr/0004-prim-metadata-snapshot-baseline.md`. Burst detection was rejected: a burst appears to be triggered by the very edit it would have to swallow.
- Evidence: `evidence/slsync-capture-9020-primdesc-alchemy-20261201-0010.log`, `evidence/slsync-capture-9021-primdesc-official-20261201-0010.log` — each holds the all-empty publish, the burst, and the single frame carrying the hand edit.

## Decisions (tapple)

1. **No live-sync** — tapple works in batches; object-explorer scope is right.
   scp-style get/put for notecards and scripts is a must-have (Phase 2).
2. **CLI only** — no MCP server. Optional agent skill doc later (Phase 5).
3. Announce before every live probe (tapple may have things turned off in-world).
4. **Scratch items permitted** on objects tapple exposes: notecards freely; scripts
   limited to llOwnerSay (LSL) / print(SLua) output, plus inventory-probing scripts
   as a second channel (see live-testing findings). The test scripts tapple wrote
   are acceptable reference material. tapple can help fix LSL/SLua if web search
   fails (the model is likely weak on LSL and blind to SLua — post-cutoff).
5. Null-asset notecards: tapple saw none in the first `put` test; later ones went
   unchecked. An in-prim script could check automatically (open item from
   checklist 3).
6. **License: LGPL-2.1** (2026-11-19). Repo now ships a `LICENSE` (LGPL 2.1 text,
   identical to the viewer's) + `license = "LGPL-2.1-only"` in pyproject.toml
   (PEP 639; verified in wheel METADATA as `License-Expression`). Rationale:
   `external-editor-json-rpc.md` is a verbatim copy of the official viewer's doc
   (Linden Lab, LGPL-2.1 — see `../viewer/doc/LICENSE-source.txt`), and handshake/
   feature-flag behaviour mirrors sl-vscode-plugin (MIT, Linden Research). LGPL-2.1
   is the more restrictive of the two and covers both; plain 2.1 without "or
   later", matching the viewer's own terms. Clarification (tapple): agents wrote
   the code while referencing sl-vscode-plugin, and translating/adapting counts
   as a derivative work — so the *code* (not just the doc file) derives from
   both projects. That doesn't change the license choice (MIT is permissive and
   compatible with an LGPL work), but LICENSE gained an "Attribution / derived
   works" section so the MIT copyright notice is carried with every copy.
   Per-file header added to `src/slsync/session.py` (the closest translation of
   their client); other files left unheadered for now.
7. **Test objects do not persist between sessions** (tapple 2026-11-21): she
   does not keep test objects in-world between sessions, and will not start.
   Agents must NOT assume any object UUID survives a session — or a viewer
   restart: after a restart, `objects list` is empty until tapple creates +
   exposes scratch objects for that session. Avatar regions vary per session
   too; check where each avatar actually logged in (viewer log) before assuming
   an object is addressable — object.request only resolves objects in the
   avatar's loaded region (2026-11-21: both `Object not found` errors traced to
   this, not a viewer bug).
8. **Exit-code semantics: `put` exits 0 when the requested change was made**
   (tapple 2026-11-21): an unconfirmed compile (save call timed out, content
   verified by read-back) still exits 0 — the transfer succeeded; the
   `warning: viewer did not confirm compilation; verified by read-back` line
   goes to STDERR (never stdout), so stdout-only consumers see confirmed
   results. The unconfirmed-compile viewer behaviour is reported separately
   (bug report item #4); the CLI must not conflate "saved, unconfirmed" with
   "failed".

## Open questions for tapple

1. ✅ RESOLVED 2026-11-18: tapple will create a new test object and expose it;
   scratch items permitted per Decisions #4.
2. ✅ RESOLVED 2026-11-19 (A/B): empty `agent_name` is Alchemy-specific, not
   luau-region-related — see bug note B2.
3. ✅ ANSWERED 2026-11-18: see "Planned use cases" below.
4. (2026-11-26, from the unattended slwatch live test — see live-testing
   findings + B11/B12 above):
   - B11 (Alchemy LSL compile failure) — post to Alchemy/Rye? (draft ready in
     Viewer bug report notes).
   - B12 (WS send failure) — needs one attended session to identify the frame
     (re-run with all tails capturing to files).
   - slwatch's `revisionFastPath`: evidence is in (the Alchemy `revision` is a
     per-prim asset-WRITE sequence shared across all of a prim's items; observed
     writes: create + successful content save; NO bump on rename, compile-rejected
     saves, or running toggles of never-run scripts; a successful start/stop
     write is untested). I left the default OFF per the handoff's gate; the
     equality-skip is sound regardless, so flipping it only saves re-fetches —
     your call.
   - In-world UI save path: I tested the external-editor (WS) save path only —
     `slsync put` goes through the same viewer save code as the in-world
     script/notecard editor, but an in-world edit was never exercised. Optional
     5-minute confirmation: edit a notecard in-world while a `slsync tail`
     runs; expect an `object.update` (T1 said the sim bumps the serial for
     external saves; in-world should be the same or stronger).
   - Standing decision (2026-11-24, still open): commit the slwatch tree?
     (It gained tools/ui-check.mjs + a `playwright` devDep + ui-shots/ overnight; see slwatch/HANDOFF.md.)

## Planned use cases (tapple, 2026-11-18)

- **Agent reads + edits notecards**: LLM understands notecard content and edits it
  based on external data tapple provides. Some prims hold *hundreds* of notecards —
  bulk listing/get is the hot path.
- **Manual disk↔prim script copy** (scp-style get/put already covers this). Naming
  conventions differ: disk = static name + file extension; prim = prefix + version
  number, no extension. sl-vscode-plugin's `-- @file` / `// @file` comment
  annotation (in-script pointer to the on-disk path) is a candidate convention for
  future put/get mapping — parked, not needed yet.
- Preprocessor for modularized scripts: explicitly out of scope for slsync.

## Design notes: tail for agents (tapple 2026-11-18 + agent analysis)

Concern 1 (tapple): `slsync tail` never completes by design, but agents need tool
calls to return before they can reason about results.

Concern 2 (tapple): **listen-before-put race** — if an agent puts a script and then
waits for the viewer's (sometimes very slow) inventory confirmation before starting
to listen, the script may finish executing before listening begins. Agent
workaround: start a background tail *before* inserting the script. This should be
the **first item in the Phase 5 skill doc**; alternative design: combine script
insertion + bounded tail into one tool call. (Deferred until tapple actually starts
using the workflow.)

Options for concern 1:

- **Bounded tail (proposed next step)**: add `--max-events N` and/or `--timeout T`
  to `tail`, exit 0 when reached. Agent workflow becomes: put script → start →
  bounded `tail --jsonl` → assert on lines → stop. No new infrastructure; fits the
  CLI-only decision. (Clumsy zero-code alternative that works today: background
  `tail --jsonl > file &` and read the file in a later step.)
- **MCP server (`slsync mcp`)**: proper home for a persistent buffer with sequence
  numbers + "events since last seq" tools, and for consolidating multiple agents.
  BUT pi requires MCP servers to be configured *before* session start
  (`~/.pi/agent/mcp.json` / `.pi/mcp.json`; no mid-session registration), so an
  agent cannot spawn-and-connect its own server on demand — it would be a
  user-configured daemon. Also: the protocol already broadcasts notifications to
  ALL concurrent connections, so N agents each running their own `tail` needs no
  consolidation for read-only streaming; a shared buffer only pays off for
  coordination/audit + full request/response visibility (see pro-MCP argument in
  live-testing findings). Context: tapple can fit ~4 models in RAM at once and
  hasn't used subagents yet.

## Testing notes

- Live viewers: Alchemy Test on **9020**, official SL viewer on **9021**
  (`slsync --url ws://127.0.0.1:9021` or `SLSYNC_URL`). Builds 2026-11-21:
  Alchemy Test 26.5.1.68594 / official Release 26.5.1.44155260796 (both
  updated from the 26.4.0/26.5.0 pair the posted bug report was written
  against). Avatar regions vary per session — see Decisions #7. **Record
  every anomaly observed during probing** (bug notes above).
- No assumed in-world state: nothing is pre-published after a viewer restart
  and no test objects persist between sessions (Decisions #7). Establish state
  fresh each session with `objects list` before any object work.
- PippinGao is tapple's ALT; Pippin has edit permission on tapple's objects and
  vice versa (so cross-ownership Explore-in-IDE works). Without edit perms the
  button is greyed/unresponsive — matches source gating (`new_button_enabled`
  requires `permModify`).
- Persistent listeners (keep "Explore in IDE" working; see B1): one per viewer,
  human mode, kinds debug,error,publish,unpublish → /tmp/tail-902{0,1}-human.txt.
  Stop: `pkill -f "slsync.*tail"` (mind self-matching compound commands — use a
  bracketed pattern like `tail --js[o]nl`); restart:
  `setsid nohup uv run slsync --url ws://127.0.0.1:90NN tail --kinds
  debug,error,publish,unpublish > /tmp/tail-90NN-human.txt 2>/dev/null &`.
- Viewer logs (great for debugging — connection/handshake/`buildAndSendPublish`/
  `launchVSCode`-failure lines; NOTE: official 26.5.0+ logs NO per-call RPC
  entries — see session-end gap list): official =
  `~/.secondlife/logs/SecondLife.log`; Alchemy =
  `~/.local/state/alchemynext/Alchemy.log`. Viewer sources: official checkout at
  `../viewer` (v26.5.0 — verify it matches the installed build before source
  archaeology), Alchemy built locally from `../NewAlchemy` (build number
  changes on rebuild).
- Test prim UUIDs: intentionally not recorded here (Decisions #7) — test
  objects do not persist between sessions. Scratch objects created for a
  session are addressed by NAME (default "Object" — the SL default name, not
  a slsync fallback) and are gone the moment tapple deletes them.
- Challenge file lands in the viewer's tmpdir as `sl_script_challenge_<uuid>.tmp`.
- Announce before every live probe (tapple may have things turned off in-world).
- Scratch test scripts used 2026-11-19 for protocol probes (all deleted after):
  llOwnerSay/llSay channel script, `error("...")` Luau script, `]` compile-error
  script — see live-testing findings above.

## Resolved: F24 timestamps in --raw/--trace logs (2026-11-22)

- USER-VISIBLE CHANGE: every `--trace` / `tail --raw` line now carries a
  local-time stamp: `[HH:MM:SS.mmm in ] <raw>` / `[HH:MM:SS.mmm out] <raw>`
  (markers keep the `<3` column padding from the pre-timestamp format). The
  stamp is `time.time()` at send/receive — the same epoch source as tail's
  --jsonl `ts` field, just wall-clock formatted to match the evidence/ wire
  captures (tools/probe_create_wire.py) and the viewer logs (local time).
  Format lives in `session.format_raw_frame(direction, frame_raw, ts=None)`;
  `ts` (epoch seconds) overrides the clock for the deterministic unit tests
  (regex asserts; timezone-independent). Human `tail` lines and `--jsonl`
  output are unchanged. Docs updated in the same change: README global flags,
  ARCHITECTURE.md --trace rule, TASKS.md --trace line, both --help texts.

## Resolved: F21 --trace global option (2026-11-21)

- Implemented: top-level `--trace` (alongside `--json`/`--timeout`) dumps every
  raw WebSocket frame of the invocation to STDERR, one line per frame,
  `[In] <raw>` / `[Out] <raw>` — handshake, calls, responses, notifications.
  The session's on_raw_frame hook feeds it; the format lives in session.py's
  `format_raw_frame`, shared with `tail --raw`. Frames stay raw (wire-identical
  JSON, never re-serialized) so captures are greppable. Wired in `cli._session`,
  so every command gets it.
- USER-VISIBLE CHANGE: `tail --raw` markers normalized `[in]`/`[out]` →
  `[In]`/`[Out]` (same commit, per the F21 decision).
- Intended agent usage: `slsync --trace <cmd> 2>/tmp/trace.log`, then grep the
  file (per F21 the redirect pattern lives here, not in --help; also belongs in
  the Phase 5 agent skill doc's "non-obvious workflows" when that lands).
- Verified live 2026-11-21 (official Release 26.5.1.44155260796 on 9021,
  published scratch object "Object"): `--trace status` → exactly 12 frames
  (6 in / 6 out: handshake, session.ok, 4 calls + responses, disconnect);
  `--trace --json objects show Object` → 6 frames with stdout staying pure
  parseable JSON; viewer frames captured byte-identical (compact JSON, string
  ids like "rpc_1066") vs our spaced JSON — proof of no re-serialization;
  `tail --raw` emits uppercase markers only. Unit tests: formatter + hook
  wiring (tests/test_session.py, tests/test_cli.py).
- Synergy (per F21): F7 step 2's wire-capture need can now use
  `slsync --trace ... 2>file` instead of tools/probe_create_wire.py; the probe
  is left as-is for now (it scripts the create-race sequence, not just framing).

## Design notes: unified on_frame hook (tapple 2026-11-21)

Replaced `on_notification` + `on_raw_frame` with one hook, per tapple (the two
hooks duplicated the read path; one hook carrying both views covers all
consumers): `on_frame(direction: Direction, frame_raw: str,
frame_parsed: dict | None)` — fired for every wire frame, both directions;
`frame_parsed` is None only when the frame is not valid JSON (such frames
were previously dropped silently — now observable). `Direction` is an enum
(IN/OUT) in session.py; the third param is named `frame_parsed` (not `json`)
to avoid shadowing the stdlib module in implementer bodies. The callback is
STRICTLY synchronous (typed and enforced — no iscoroutine tolerance, which
the old on_notification had; if a consumer ever needs async, type the hook
as Awaitable then, per tapple 2026-11-21). Same ruling applied to the
on_request handler in the same pass: RequestHandler is now strictly sync
(Callable[[dict | None], Any]) — not cosmetic there, it is safe: handlers
run inside the read loop, so an async handler awaiting this session's own
response would deadlock. (The only registered handler in the repo is a sync
test lambda.) Consumers wanting
inbound notifications filter `Direction.IN` + parsed + no `"id"` key (the
exact JSON-RPC notification shape). Outbound frames carry their parsed dict
for free (session.py holds it before json.dumps). `--trace tail` (human mode)
keeps working: tail chains the trace hook into its own on_frame. The internal
bounded `s.notifications` log (used by explore/scripts polling) is unchanged.
supersedes the hook names in the F21 resolved note above, which recorded the
state at that time). This hook is also the base for the planned raw-frame
terminal colouring (reuse _use_color/_paint in cli.py; files stay clean).

Final design (2026-11-21, tapple): the classifier is TOTAL —
cli._classify_tail_frame(direction, frame_parsed) -> TailKind never returns
None; every possible wire frame maps to a kind, which is what lets tail
--raw / --trace colour every line it prints. 13 kinds: console (owner_say,
debug, error — Luau errors share the error kind), system (session.ok,
update, compiled, publish, unpublish, unknown notifications, our
disconnect — human mode prints just the method), call traffic (call/call_in,
response_ok/response_error, response_out_ok/response_out_error — inbound and
outbound are distinct kinds sharing a colour, per tapple), protocol errors
(malformed, invalid, invalid_response — white on red). Colours are basic
ANSI only (16 colours — tapple's tweakability requirement: the terminal's
own palette applies) in TAIL_COLORS, the single colour home; the classifier
encodes every colour-relevant distinction into the kind. Raw/trace markers
reverted to [in ]/[out] (column-aligned, f"[{direction.value:<3}]") —
retracts F21's [In]/[Out] normalization; --help/README/ARCHITECTURE updated
to match. Default --kinds is owner_say,debug,error; all other kinds are
opt-in, so the only default-output change is that Luau errors render red
like LSL. tools/preview_palette.py renders the palette for terminal review.

## Resolved: morning checklist (after unattended night work, 2026-11-18)

1. ✅ CONFIRMED by tapple: AO scripts intact, no stray notecards seen.
2. ✅ CONFIRMED: ground prim was empty; tapple was still sitting on it.
3. ✅ RESUMED & done: test objects created and exposed (see B1 round).
4. ⏸ DEFERRED (tapple's other project): the models.json image-input fix was lost
   in a botched restart; she wants a permanent fix (may move from unsloth studio
   toward lemonade — the fix may become moot).
