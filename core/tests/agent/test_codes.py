"""Sign-in codes from mail and phone notifications (D-GE)."""

import base64
from datetime import UTC, datetime

import pytest

from clark.agent import codes
from clark.agent.codes import Codes, extract
from clark.common.credentials import CredentialError
from clark.kernel.google import GoogleError

NOW = 1_800_000_000.0
KAIST = """KAIST Mailing Service KAIST에서 안내드립니다. Dear KAIST customer Your instant authentification code is below
for KAIST services. Best regards. KAIST 고객님께 본인 인증번호는 아래와 같습니다. 감사합니다. 482915 34141 대전광역시 유성구 대학로"""

DUO = "+1 212-685-2458\n[국외발신]\nSMS passcodes: 1527111"  # UC Berkeley's Duo, 2026-12-28


@pytest.mark.parametrize(
    ("text", "code"),
    [
        (KAIST, "482915"),
        ("[Web발신]\n[카카오] 인증번호 [7391]를 입력해 주세요. 문의 1577-3754", "7391"),
        ("G-203948 is your Google verification code.", "203948"),
        ("Your Slack confirmation code: 123-456", "123456"),
        ("인증번호는 482 915 입니다 (2026-12-26 22:00)", "482915"),
        ("Enter this security code: 55120873. Call 02-1234-5678", "55120873"),
        ("Your Steam login code is K7Q9X", "K7Q9X"),
        (DUO, "1527111"),
        ("[국외발신]\nYour verification codes: 482915", "482915"),
        ("[국외발신] SMS codes: 482915", "482915"),
        ("Codes for your sign-in: 482915", "482915"),
        ("Promo codes: 20000 won off", None),
        ("https://a.example/123456 Your verification code is on its way", None),
        ("주문번호 482915가 배송되었습니다", None),
        ("Use promo code SAVE20 for 20000 won off", None),
        ("인증번호를 보냈습니다", None),
    ],
)
def test_extract(text, code):
    assert extract(text) == code


@pytest.fixture(autouse=True)
def fresh(monkeypatch):
    monkeypatch.setattr(Codes, "USED", {})


def note(text, ago=5.0, app="Messages", title="KAIST", key="k1"):
    at = datetime.fromtimestamp(NOW - ago, UTC).isoformat()
    return {"device_id": "d1", "key": key, "app": app, "title": title, "text": text, "posted_at": at}


class Db:
    def __init__(self, *rows):
        self.rows = list(rows)

    async def select(self, table, in_):
        assert table == "phone_notifications"
        return [r for r in self.rows if r["device_id"] in in_["device_id"]]


class Mail:
    """One account; `mails`: id -> (from, body, age in seconds)."""

    def __init__(self, mails=None, error=None):
        self.mails, self.error, self.fetched = mails or {}, error, []

    async def call(self, method, url, params):
        if self.error:
            raise self.error
        if url.endswith("/messages"):
            return {"messages": [{"id": i} for i in self.mails]}
        key = url.rsplit("/", 1)[1]
        self.fetched.append(key)
        sender, body, ago = self.mails[key]
        return {
            "internalDate": str(int((NOW - ago) * 1000)),
            "payload": {
                "mimeType": "text/plain",
                "headers": [{"name": "From", "value": sender}, {"name": "Subject", "value": "Code"}],
                "body": {"data": base64.urlsafe_b64encode(body.encode()).decode()},
            },
        }


def made(db=None, mail=None, on_sleep=None, **permissions):
    now = [NOW]

    async def sleep(s):
        now[0] += s
        if on_sleep:
            on_sleep()

    perms = permissions or {"devices": ["d1"], "google_accounts": ["a@x"]}
    return Codes(db or Db(), {"permissions": perms}, lambda account: mail or Mail(), lambda: now[0], sleep)


async def test_a_code_by_mail_or_by_notification():
    assert await made(mail=Mail({"m1": ("KAIST <sso@kaist.ac.kr>", KAIST, 3)})).take() == "482915"
    assert await made(Db(note("인증번호 [739120]"))).take() == "739120"
    title, text = DUO.split("\n", 1)
    assert await made(Db(note(text, title=title))).take() == "1527111"


async def test_it_waits_for_the_message_and_reads_a_mail_once():
    db, mail = Db(), Mail({"m0": ("News", "Hello", 9)})
    assert await made(db, mail, lambda: db.rows.append(note("인증번호 111222"))).take() == "111222"
    assert mail.fetched == ["m0"]


async def test_newest_of_one_service_and_never_twice():
    c = made(Db(note("인증번호 111111", 90, key="a"), note("인증번호 222222", 4, key="b")))
    assert await c.take() == "222222"
    assert await c.take() == "222222"  # it was not typed yet: the field may have refused it
    c.typed()
    with pytest.raises(CredentialError, match="No new code came"):  # the older one was replaced
        await c.take()


async def test_two_services_need_a_name():
    db = Db(note("인증번호 111111", key="a"), note("인증번호 222222", title="BANK", key="b"))
    with pytest.raises(CredentialError, match="More than one service") as e:
        await made(db).take()
    assert "BANK" not in str(e.value) and "2222" not in str(e.value)
    assert await made(db).take("kaist") == "111111"


async def test_old_foreign_and_hidden_messages_give_nothing():
    old = note("인증번호 111111", codes.FRESH_SECONDS + 1)
    foreign = note("인증번호 222222") | {"device_id": "d2"}
    with pytest.raises(CredentialError, match="No new code came"):
        await made(Db(old, foreign)).take()
    with pytest.raises(CredentialError, match="phone hides codes"):
        await made(Db(note("Sensitive notification content hidden"))).take()
    with pytest.raises(CredentialError, match="there is none"):
        await made(Db(note("인증번호 111111")), web=True).take()


async def test_a_mail_failure_leaves_the_phone():
    broken = Mail(error=GoogleError("backendError"))
    assert await made(Db(note("인증번호 111111")), broken).take() == "111111"
    with pytest.raises(CredentialError, match="could not be read"):
        await made(mail=broken).take()
