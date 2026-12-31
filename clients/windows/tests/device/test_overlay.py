import asyncio
import json
import uuid
from datetime import UTC, datetime, timedelta

import pytest

from clark.device import overlay
from clark.device.overlay import ALARM, RING, Overlay, control_notice, critical_cards
from clark.device.toast import Toasts
from clark.protocol.contracts import (
    About,
    ApprovalItem,
    Call,
    CallHangup,
    Critical,
    NotifyState,
    ReadCritical,
    Reports,
    TalkStart,
    TalkWanted,
)

NOW = datetime(2026, 12, 20, 5, 0, tzinfo=UTC)
CALL, APPROVAL, CRITICAL = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()


def state(**kw) -> NotifyState:
    base = {
        "version": 1,
        "reports": Reports(count=0, high=0, through=None),
        "critical": [],
        "stop": False,
        "approvals": [],
        "core_down": False,
        "home": None,
    }
    return NotifyState.model_validate({**base, **kw})


EVERYTHING = state(
    reports=Reports(count=3, high=2, through=NOW),
    stop=True,
    approvals=[ApprovalItem(id=APPROVAL, agent="mail", summary="Re: contract to Minsu Kim", created_at=NOW)],
    core_down=True,
    call=Call(id=CALL, state="ringing", ring_until=NOW + timedelta(seconds=24), device_id=None),
    critical=[Critical(id=CRITICAL, body="Someone is signing in\nFrom a new device.", created_at=NOW)],
)


def test_the_critical_card():
    sent: list = []
    cards = critical_cards(EVERYTHING, lambda tap: sent.append(tap(7)), sent.append)
    assert cards.keys() == {str(CRITICAL)}  # everything else is a toast
    card, actions = cards[str(CRITICAL)]
    assert (card["kind"], card["title"], card["body"], sorted(actions)) == (
        "critical",
        "Someone is signing in",
        "From a new device.",
        ["confirm", "dismiss"],
    )
    actions["dismiss"]()
    actions["confirm"]()
    assert sent == [
        ReadCritical(id=CRITICAL, seq=7),
        ReadCritical(id=CRITICAL, seq=7),
        TalkWanted(about=About(kind="critical", id=CRITICAL)),  # read, and a talk about it
    ]


class FakeToasts:
    """Records what each `apply` would show, by name, and the talk toast while there is one."""

    def __init__(self):
        self.shown: dict = {}
        self.log: list = []
        self.in_app = False

    def apply(self, state, linked=True, in_app=False):
        self.in_app = in_app
        self.log.append(
            {
                name
                for name, on in {
                    "reports": state.reports.count,
                    "stop": state.stop,
                    "approvals": state.approvals,
                    "core": state.core_down,
                    "call": state.call,
                    "critical": state.critical,
                }.items()
                if on
            }
        )

    def use_native(self, native):
        pass

    def talk(self, call_id):
        if call_id:
            self.log.append(("talk", call_id))


REST = {"reports", "stop", "approvals", "core"}


class FakeVoice:
    def __init__(self, talk):
        self.talk, self.muted, self.said, self.state = talk, False, "Hello", "speaking"
        self.ended = 0
        self.opened = 100.0

    def mute(self, on):
        self.muted = on

    def end(self):
        self.ended += 1


class App:
    """A stand-in for the UI app's listener: it proves the token (or a wrong one), records every line after the
    handshake, and confirms shown cards when `ack` is set."""

    def __init__(self, token: str = "secret", ack: bool = True):
        self.token, self.ack = token, ack
        self.lines: asyncio.Queue = asyncio.Queue()
        self.raw: list[bytes] = []
        self.conns: list = []
        self.authed = False

    async def serve(self, reader, writer):
        self.conns.append(writer)
        hello = await reader.readline()
        self.raw.append(hello)
        nonce = "ab" * 16
        proof = {"type": "proof", "nonce": nonce, "mac": overlay.mac(self.token, "app", json.loads(hello)["nonce"])}
        writer.write(json.dumps(proof).encode() + b"\n")
        auth = await reader.readline()
        self.raw.append(auth)
        if not auth:
            return
        self.authed = json.loads(auth) == {"type": "auth", "mac": overlay.mac(self.token, "device", nonce)}
        while line := await reader.readline():
            self.raw.append(line)
            m = json.loads(line)
            if self.ack and m["type"] == "show":
                writer.write(json.dumps({"type": "shown", "tag": m["tag"], "nonce": m["nonce"]}).encode() + b"\n")
            await self.lines.put(m)
        await self.lines.put({"type": "closed"})

    async def start(self, tmp_path):
        self.server = await asyncio.start_server(self.serve, "127.0.0.1", 0)
        port = self.server.sockets[0].getsockname()[1]
        (tmp_path / "overlay.json").write_text(json.dumps({"port": port, "token": "secret"}))
        return self

    async def next(self) -> dict:
        return await asyncio.wait_for(self.lines.get(), 5)


def overlay_for(tmp_path, voice=None, sent=None, sounds=None, toasts=None) -> Overlay:
    sent = sent if sent is not None else []
    o = Overlay(
        toasts or FakeToasts(),
        click=lambda tap: sent.append(tap(1)),
        voice=sent.append,  # type: ignore[arg-type]
        voice_of=lambda: voice,
        path=lambda: tmp_path / "overlay.json",
        play=(sounds if sounds is not None else []).append,
        now=lambda: NOW,
        trust=lambda path: True,
    )
    o.linked(True)
    return o


async def until(check) -> None:
    async with asyncio.timeout(10):
        while not check():
            await asyncio.sleep(0.01)


async def connected(o: Overlay) -> asyncio.Task:
    task = asyncio.create_task(o.run())
    await until(lambda: o.writer is not None)
    return task


async def test_the_app_draws_and_answers(tmp_path):
    """The channel end to end against a stand-in app: the handshake, the cards only it can draw, a press back, the
    toasts beside them, and toasts for everything when the app goes away."""
    app = await App().start(tmp_path)
    toasts, sent, sounds = FakeToasts(), [], []
    voice = FakeVoice(TalkStart(conversation_id=uuid.uuid4(), stt=[], tts=[], call_id=CALL))
    o = overlay_for(tmp_path, voice, sent, sounds, toasts)
    o.apply(EVERYTHING)
    assert toasts.log == [REST | {"call", "critical"}]  # no app yet: all of it
    task = await connected(o)
    try:
        assert await app.next() == {"type": "device"}
        shown = {m["tag"]: m for m in [await app.next(), await app.next()]}
        assert shown.keys() == {"talk", str(CRITICAL)}
        assert app.authed and b"secret" not in b"".join(app.raw)  # the token never crosses the socket
        assert toasts.log[1:] == [REST]  # the critical is a card, and the call waits until it is read
        assert shown["talk"]["kind"] == "in_call" and shown["talk"]["text"] == "Hello"
        assert sounds == [ALARM]
        app.conns[0].write(json.dumps({"type": "press", "tag": "talk", "button": "end"}).encode() + b"\n")
        app.conns[0].write(json.dumps({"type": "press", "tag": "talk", "button": "mute"}).encode() + b"\n")
        await until(lambda: voice.muted)  # the later press
        assert sent == [CallHangup(call_id=CALL)]
        o.apply(state(call=EVERYTHING.call))  # everything else read
        gone, talk = await app.next(), await app.next()
        assert (gone["type"], gone["tag"], talk["tag"], talk["muted"]) == ("hide", str(CRITICAL), "talk", True)
        assert toasts.log[-1] == {"call"} and sounds == [ALARM, None]  # Windows rings for its own toast
        app.conns[0].close()
        await until(lambda: toasts.log[-1] == ("talk", CALL))
        assert toasts.log[-2] == {"call"}
    finally:
        task.cancel()
        app.server.close()


async def test_a_listener_without_the_token_gets_nothing(tmp_path):
    """A wrong proof: no auth, no card, no token goes out, and the native toasts stay."""
    app = await App(token="not it").start(tmp_path)
    toasts = FakeToasts()
    o = overlay_for(tmp_path, toasts=toasts)
    o.apply(EVERYTHING)
    task = asyncio.create_task(o.run())
    try:
        await until(lambda: len(app.raw) == 2)  # the hello, then the overlay hung up
        assert app.raw[1] == b"" and json.loads(app.raw[0])["type"] == "hello"
        assert o.writer is None and not app.authed and toasts.log == [REST | {"call", "critical"}]
        assert b"secret" not in b"".join(app.raw)
    finally:
        task.cancel()
        app.server.close()


async def test_a_port_outside_the_user_range_is_never_dialled(tmp_path, monkeypatch):
    dialled = []

    async def dial(*args, **kw):
        dialled.append(args)
        raise OSError("refused")

    monkeypatch.setattr(asyncio, "open_connection", dial)
    for port in (80, 0, 70000):
        (tmp_path / "overlay.json").write_text(json.dumps({"port": port, "token": "secret"}))
        o = overlay_for(tmp_path)
        with pytest.raises(ValueError, match=f"names port {port}"):
            await o._session()
    assert dialled == []


def card_of(tmp_path, seconds: float, purpose: str | None = None):
    return control_notice(seconds, purpose, path=lambda: tmp_path / "overlay.json", trust=lambda path: True)


async def test_the_control_notice_is_a_card_with_its_end_and_purpose(tmp_path):
    """Its bar empties to `until`; its connection's end takes it away."""
    app = await App().start(tmp_path)
    try:
        before = overlay._ms(datetime.now(UTC))
        assert await card_of(tmp_path, 0.05, "Read the mail") == 0  # confirmed, shown the whole time
        show = await app.next()
        assert (show["type"], show["tag"], show["kind"], show["purpose"]) == (
            "show",
            "notice",
            "notice",
            "Read the mail",
        )
        assert before + 50 <= show["until"] <= overlay._ms(datetime.now(UTC)) + 50
        assert app.authed and await app.next() == {"type": "closed"}
        assert b"secret" not in b"".join(app.raw)
    finally:
        app.server.close()


async def test_the_notice_counts_only_once_the_app_confirms_it(tmp_path, monkeypatch):
    app = await App(ack=False).start(tmp_path)
    try:
        monkeypatch.setattr(overlay, "ACK_SECONDS", 0.3)
        assert await card_of(tmp_path, 0.05) == 0.05  # never confirmed: the toast shows all of it
        monkeypatch.undo()
        app.ack = True
        notice = asyncio.create_task(card_of(tmp_path, 2))
        assert [(await app.next())["type"] for _ in range(3)] == ["show", "closed", "show"]  # the first card, this one
        await asyncio.sleep(0.1)  # confirmed, and shown for a while
        app.conns[-1].close()  # dropped during the notice: the toast shows the rest
        assert 1 < await notice < 2
    finally:
        app.server.close()


async def test_the_owners_refusal_takes_the_notice_card_away_at_once(tmp_path):
    """The Copilot key during the notice: control.py cancels it."""
    app = await App().start(tmp_path)
    try:
        notice = asyncio.create_task(card_of(tmp_path, 60))
        assert (await app.next())["type"] == "show"
        await asyncio.sleep(0.1)
        notice.cancel()
        assert await app.next() == {"type": "closed"}
    finally:
        app.server.close()


async def test_notice_without_the_app_leaves_it_to_the_toast(tmp_path):
    assert await card_of(tmp_path, 0.01) == 0.01  # no overlay.json
    app = await App(token="not it").start(tmp_path)
    try:
        assert await card_of(tmp_path, 0.01) == 0.01  # another program on the port: it is shown nothing
        assert not app.authed and [json.loads(r)["type"] for r in app.raw if r] == ["hello"]
    finally:
        app.server.close()


async def test_a_shown_counts_only_with_the_nonce_of_this_show(tmp_path, monkeypatch):
    """A forged nonce and one replayed from an earlier notice are ignored: the toast shows it."""
    monkeypatch.setattr(overlay, "ACK_SECONDS", 0.5)
    app = await App(ack=False).start(tmp_path)
    try:
        nonces = ["f" * 32]
        for _ in range(2):
            notice = asyncio.create_task(card_of(tmp_path, 0.05))
            show = await app.next()
            assert show["nonce"] not in nonces  # a fresh nonce per show
            app.conns[-1].write(json.dumps({"type": "shown", "tag": "notice", "nonce": nonces[-1]}).encode() + b"\n")
            assert await notice == 0.05
            assert await app.next() == {"type": "closed"}
            nonces.append(show["nonce"])
    finally:
        app.server.close()


class Toaster:
    """Windows' own side: the native toasts in sight, by tag."""

    def __init__(self):
        self.up: dict = {}

    def clear_toasts(self):
        self.up.clear()

    def show_toast(self, toast):
        self.up[toast.tag] = toast

    def remove_toast(self, toast):
        self.up.pop(toast.tag, None)


def real_toasts(sent: list, quiet=lambda: False) -> tuple[Toasts, Toaster]:
    toaster = Toaster()
    return Toasts(
        on_click=sent.append, post=lambda f, *a: f(*a), toaster=toaster, on_voice=sent.append, quiet=quiet
    ), toaster


async def cards_until(app: App, count: int) -> dict[str, dict]:
    """The next `count` messages, the last by tag."""
    return {m["tag"]: m for m in [await app.next() for _ in range(count)]}


async def test_every_notification_is_the_apps_card_while_it_runs(tmp_path):
    """D-GF: no native toast beside the app; the same rules decide what shows and what sounds."""
    app = await App().start(tmp_path)
    sent, sounds, chimes = [], [], []
    toasts, toaster = real_toasts(sent)
    o = overlay_for(tmp_path, sent=sent, sounds=sounds, toasts=toasts)
    o.chime = lambda: chimes.append(1)
    o.apply(state(reports=Reports(count=1, high=0, through=NOW)))
    assert toaster.up.keys() == {"reports"}  # no app yet: Windows' own
    task = await connected(o)
    try:
        await app.next()  # "device"
        first = await app.next()
        assert (first["kind"], first["title"], first["place"]) == ("toast", "New reports: 1", "chat")
        assert first["quiet"] and not toaster.up and not chimes  # told already: it moves to the tray without a banner
        full = EVERYTHING.model_copy(update={"critical": []})
        full = full.model_copy(
            update={"call": full.call.model_copy(update={"ring_until": datetime.now(UTC) + timedelta(seconds=24)})}
        )
        o.apply(full)
        cards = await cards_until(app, 5)
        assert not toaster.up
        assert cards["reports"]["title"] == "New reports: 3 (2 high)" and not cards["reports"]["quiet"]
        assert cards["stop"]["buttons"] == [{"id": "clear_stop", "label": "Resume Clark"}]
        assert cards[str(APPROVAL)]["place"] == "approval" and cards[str(APPROVAL)]["buttons"] == []
        assert cards["core"]["title"] == "Clark Core is not responding"
        assert cards["call"]["kind"] == "call" and [b["label"] for b in cards["call"]["buttons"]] == [
            "Answer",
            "Decline",
        ]
        assert cards["call"]["until"] == overlay._ms(full.call.ring_until)
        assert len(chimes) == 4 and sounds == [RING]  # a sound for each new one; the ring loops its own
        app.conns[0].write(json.dumps({"type": "press", "tag": "stop", "button": "clear_stop"}).encode() + b"\n")
        app.conns[0].write(json.dumps({"type": "press", "tag": "call", "button": "0"}).encode() + b"\n")
        await until(lambda: sent)  # the later press
        (answer,) = sent  # the stop is the app's to clear, behind its owner checks
        assert answer.type == "call_answer" and answer.call_id == CALL
        o.apply(full.model_copy(update={"reports": Reports(count=4, high=2, through=NOW)}))
        more = await app.next()
        assert more["title"] == "New reports: 4 (2 high)" and len(chimes) == 4  # no new high report: silent, as before
        toasts.note("Not connected to Clark.")
        o.sync()
        assert (await app.next())["title"] == "Not connected to Clark."
        o.apply(state())
        gone = await cards_until(app, 5)
        assert {m["type"] for m in gone.values()} == {"hide"} and "note" not in gone and sounds == [RING, None]
        o.apply(full)
        app.conns[0].close()
        # the app went: Windows' own again
        await until(lambda: toaster.up.keys() >= {"reports", "stop", "core", "call", str(APPROVAL)})
        assert toaster.up["reports"].suppress_popup and not toaster.up["call"].suppress_popup
    finally:
        task.cancel()
        app.server.close()


async def test_do_not_disturb_keeps_notifications_quiet_but_not_the_critical(tmp_path):
    app = await App().start(tmp_path)
    sent, sounds, chimes = [], [], []
    toasts, _ = real_toasts(sent, quiet=lambda: True)
    o = overlay_for(tmp_path, sent=sent, sounds=sounds, toasts=toasts)
    o.chime = lambda: chimes.append(1)
    task = await connected(o)
    try:
        await app.next()  # "device"
        call = Call(id=CALL, state="ringing", ring_until=datetime.now(UTC) + timedelta(seconds=24), device_id=None)
        o.apply(state(reports=Reports(count=1, high=1, through=NOW), call=call))
        cards = await cards_until(app, 2)
        # a call never breaks through
        assert all(c["quiet"] for c in cards.values()) and not chimes and not sounds
        o.apply(EVERYTHING)
        await until(lambda: sounds)
        assert sounds == [ALARM]  # a critical does
    finally:
        task.cancel()
        app.server.close()


async def test_another_process_tells_the_owner_through_the_app(tmp_path):
    """The supervisor's line about the database: a card that stays after its connection."""
    chimes: list = []
    how = {"path": lambda: tmp_path / "overlay.json", "trust": lambda path: True, "chime": lambda: chimes.append(1)}
    assert not await overlay.announce("It broke", quiet=lambda: False, **how) and not chimes  # no app: told another way
    app = await App().start(tmp_path)
    try:
        assert await overlay.announce("It broke", quiet=lambda: False, **how)
        card = await app.next()
        assert (card["kind"], card["title"], card["keep"], card["quiet"]) == ("toast", "It broke", True, False)
        assert len(chimes) == 1
        assert await overlay.announce("It broke", quiet=lambda: True, **how) and len(chimes) == 1
    finally:
        app.server.close()


def test_quiet_is_do_not_disturb_or_a_full_screen_app(monkeypatch):
    from types import SimpleNamespace

    import winrt.windows.ui.notifications as wn

    from clark.device import toast

    mode, full = wn.ToastNotificationMode.UNRESTRICTED, 5  # QUNS_ACCEPTS_NOTIFICATIONS

    def query(ref):
        ref._obj.value = full
        return 0

    monkeypatch.setattr(
        wn, "ToastNotificationManager", SimpleNamespace(get_default=lambda: SimpleNamespace(notification_mode=mode))
    )
    monkeypatch.setattr(toast.ctypes, "WinDLL", lambda name: SimpleNamespace(SHQueryUserNotificationState=query))
    assert not toast.quiet_now()
    full = 3  # a game over the whole screen
    assert toast.quiet_now()
    full, mode = 5, wn.ToastNotificationMode.PRIORITY_ONLY
    assert toast.quiet_now()
    monkeypatch.setattr(wn, "ToastNotificationManager", None)  # unreadable: shown, never lost
    assert not toast.quiet_now()


async def test_owner_decisions_from_the_socket_do_nothing(tmp_path):
    """Approving is the app's, through ui-api, and the rest the toasts': a press of them here sends nothing."""
    app = await App().start(tmp_path)
    sent: list = []
    o = overlay_for(tmp_path, sent=sent)
    o.apply(EVERYTHING)
    task = await connected(o)
    try:
        for tag, button in ((str(APPROVAL), "approve"), ("stop", "clear_stop"), ("call", "answer")):
            app.conns[0].write(json.dumps({"type": "press", "tag": tag, "button": button}).encode() + b"\n")
        app.conns[0].write(b'{"type": "active", "value": true}\n')
        await until(lambda: o.active)  # sent last, so the presses were read
        assert sent == []
    finally:
        task.cancel()
        app.server.close()


async def test_the_app_says_when_the_owner_is_in_it_and_opens_where_a_toast_was_clicked(tmp_path, monkeypatch):
    started = []
    monkeypatch.setattr(overlay, "open_app", started.append)
    app = await App().start(tmp_path)
    toasts = FakeToasts()
    o = overlay_for(tmp_path, toasts=toasts)
    o.apply(EVERYTHING)
    toasts.on_open("approval")  # type: ignore[attr-defined]
    assert started == ["approval"]  # not running: started there
    task = await connected(o)
    try:
        app.conns[0].write(b'{"type": "active", "value": true}\n')
        await until(lambda: toasts.in_app)
        toasts.on_open("chat")  # type: ignore[attr-defined]
        assert [(await app.next())["type"] for _ in range(2)] == ["device", "show"]
        assert await app.next() == {"type": "open", "place": "chat"} and len(started) == 1
        app.conns[0].close()
        await until(lambda: not toasts.in_app)  # gone: nobody is in it
    finally:
        task.cancel()
        app.server.close()


def test_the_channel_file_must_be_plain_and_mine(tmp_path, monkeypatch):
    f = tmp_path / "overlay.json"
    f.write_text("{}")
    assert overlay.trusted(f)
    link = tmp_path / "link.json"
    try:
        link.symlink_to(f)
    except OSError:
        pass  # no symlink right here (no developer mode): the reparse test below still runs
    else:
        assert not overlay.trusted(link)
    monkeypatch.setattr(overlay, "_owner", lambda path: object())  # someone else's
    assert not overlay.trusted(f)


def test_a_reparse_point_is_refused(tmp_path, monkeypatch):
    f = tmp_path / "overlay.json"
    f.write_text("{}")
    real = overlay.os.lstat

    class Reparse:
        def __init__(self, st):
            self.st_mode, self.st_file_attributes = st.st_mode, st.st_file_attributes | 0x400

    monkeypatch.setattr(overlay.os, "lstat", lambda p: Reparse(real(p)) if str(p) == str(f) else real(p))
    assert not overlay.trusted(f)


async def test_an_untrusted_channel_file_is_never_dialled(tmp_path, monkeypatch):
    (tmp_path / "overlay.json").write_text(json.dumps({"port": 5000, "token": "secret"}))
    dialled = []

    async def dial(*args, **kw):
        dialled.append(args)
        raise OSError("refused")

    monkeypatch.setattr(asyncio, "open_connection", dial)
    o = Overlay(FakeToasts(), click=print, voice=print, path=lambda: tmp_path / "overlay.json", trust=lambda p: False)  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="a link or not this user's"):
        await o._session()
    assert dialled == []


async def test_without_a_link_nothing_rings_and_dismiss_still_works(tmp_path):
    app = await App().start(tmp_path)
    sent, sounds, toasts = [], [], FakeToasts()
    o = overlay_for(tmp_path, sent=sent, sounds=sounds, toasts=toasts)
    o.apply(state(critical=EVERYTHING.critical, call=EVERYTHING.call))
    task = await connected(o)
    try:
        await app.next()  # "device"
        assert (await app.next())["tag"] == str(CRITICAL) and sounds == [ALARM]
        o.linked(False)
        assert (await app.next())["linked"] is False
        assert sounds == [ALARM, None]
        o.press(str(CRITICAL), "confirm")  # no talk can start: nothing is read either
        assert sent == []
        o.press(str(CRITICAL), "dismiss")
        assert (await app.next())["type"] == "hide" and sent == [ReadCritical(id=CRITICAL, seq=1)]
        assert toasts.log[-1] == set()  # no link: a call could not be answered
        o.linked(True)
        o.apply(state(critical=EVERYTHING.critical))  # sent before the read arrived
        assert str(CRITICAL) not in o.shown and sounds[-1] is None
    finally:
        task.cancel()
        app.server.close()


def test_the_pill_carries_the_state_and_the_words(tmp_path):
    voice = FakeVoice(TalkStart(conversation_id=uuid.uuid4(), stt=[], tts=[]))
    card, _ = overlay_for(tmp_path, voice).cards()["talk"]
    assert (card["kind"], card["state"], card["text"], card["muted"]) == ("pill", "speaking", "Hello", False)


async def test_the_level_goes_out_only_while_a_talk_shows(tmp_path):
    app = await App().start(tmp_path)
    voice = FakeVoice(TalkStart(conversation_id=uuid.uuid4(), stt=[], tts=[]))
    o = overlay_for(tmp_path, voice)
    o.level(0.5)  # no app yet
    task = await connected(o)
    try:
        await app.next()  # "device"
        assert (await app.next())["tag"] == "talk"
        o.level(0.4321)
        assert await app.next() == {"type": "level", "value": 0.432}
        voice.talk = None
        o.sync()
        o.level(0.5)
        o.apply(EVERYTHING)
        assert [(await app.next())["type"] for _ in range(2)] == ["hide", "show"]  # no level between
    finally:
        task.cancel()
        app.server.close()


async def test_a_report_starts_the_app_and_tells_why_it_did_not_show(tmp_path, monkeypatch):
    app, answers, started = App(ack=False), [{"problem": None}, {"problem": "no\x1b[31m WebView2"}], []
    monkeypatch.setattr(overlay.asyncio, "sleep", lambda s, real=asyncio.sleep: real(0.05))
    file = tmp_path / "overlay.json"

    async def show():
        return await overlay.show_report(
            tmp_path / "보고.html",
            "Mail",
            file,
            start=lambda place: started.append(asyncio.create_task(app.start(tmp_path))),
        )

    async def answer():
        for a in answers:
            while (m := await app.lines.get()) == {"type": "closed"}:  # the last report's connection
                pass
            assert m == {"type": "report", "path": str(tmp_path / "보고.html"), "by": "Mail"}
            app.conns[-1].write(json.dumps({"type": "report", **a}).encode() + b"\n")

    answering = asyncio.create_task(answer())
    try:
        assert await show() is None and len(started) == 1  # it was not running
        assert await show() == "no WebView2" and len(started) == 1
        await answering
        app.token = "changed"
        assert "not Clark's" in await show()
        app.server.close()
        file.unlink()
        monkeypatch.setattr(overlay, "REPORT_SECONDS", 0)
        assert "not running" in await overlay.show_report(tmp_path / "x.html", None, file, start=lambda place: None)
    finally:
        app.server.close()
