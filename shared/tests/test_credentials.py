import json
from pathlib import Path

import pytest

from clark.common import credentials as c

SEED = "GEZDGNBVGY3TQOJQGEZDGNBVGY3TQOJQ"  # RFC 6238 SHA1 test key "12345678901234567890"
CASES = json.loads((Path(__file__).parents[2] / "contracts/device/site_cases.json").read_text(encoding="utf-8"))


@pytest.mark.parametrize(
    "at,code",
    [
        (59, "94287082"),
        (1111111109, "07081804"),
        (1111111111, "14050471"),
        (1234567890, "89005924"),
        (2000000000, "69279037"),
        (20000000000, "65353130"),
    ],
)
def test_totp_rfc6238_vectors(at, code):
    assert c.totp_code(c.Totp(SEED, digits=8), at) == code


def test_otpauth_uri_parsed():
    t = c.parse_totp(
        "otpauth://totp/Example:me?secret=gezd gndb&issuer=Example&digits=8&period=60&algorithm=sha256".replace(" ", "")
    )
    assert t == c.Totp("GEZDGNDB", 8, 60, "SHA256")
    assert c.parse_totp("gezd gnbv gy3t") == c.Totp("GEZDGNBVGY3T")
    with pytest.raises(c.CredentialError):
        c.parse_totp("not base32 !")


def test_code_waits_near_period_end():
    t = c.Totp(SEED)
    assert c.code_for_typing(t, 100.0, 5) == (c.totp_code(t, 100.0), 0.0)  # 20 s left
    code, wait = c.code_for_typing(t, 118.0, 5)  # 2 s left: the next period's code, after the wait
    assert wait == pytest.approx(2.0) and code == c.totp_code(t, 120.0) != c.totp_code(t, 118.0)


def test_entry_repr_hides_values():
    e = c.Entry("alice-user", "hunter2-password", c.Totp(SEED))
    text = repr(e) + repr(e.totp)
    assert not any(v in text for v in ("alice-user", "hunter2-password", SEED))
    assert c.parse(c.dump(e)) == e


def test_digits_only_accepts_ascii_digits_only():
    """A number keypad has one key per ASCII digit and none for '²' or '٣', which `str.isdigit` accepts."""
    assert c.digits_only("0917") and c.digits_only("7")
    assert not any(map(c.digits_only, ("", "12a4", "12 34", "1²", "١٢٣٤", "-1", "1.0")))


@pytest.mark.parametrize("case", CASES, ids=lambda x: f"{x['app']}-{x['host']}-{x['expect']}")
def test_site_cases(case):
    assert c.site_allowed(case["host"], case["app"], case["apps"], case["sites"]) == case["expect"]


def test_site_cases_shared():
    """One browser list for both platforms: every address-bar browser of uia, the Android ones, and Kotlin's copy."""
    import re

    from clark.screen import uia

    assert {f"{s}.exe" for s in uia.BROWSERS} <= set(c.BROWSERS)
    assert {
        "com.android.chrome",
        "com.sec.android.app.sbrowser",
        "org.mozilla.firefox",
        "com.microsoft.emmx",
        "com.brave.browser",
    } <= set(c.BROWSERS)
    assert any(x["app"] in ("firefox.exe", "org.mozilla.firefox", "com.brave.browser") for x in CASES)
    kt = Path(__file__).parents[2] / "clients/android/app/src/main/java/com/aston4215/clark/control/Actions.kt"
    block = re.search(r"val BROWSERS =\s+setOf\((.*?)\)", kt.read_text(encoding="utf-8"), re.DOTALL).group(1)
    assert set(re.findall(r'"([^"]+)"', block)) == set(c.BROWSERS)


def test_every_android_browser_has_an_address_bar_id():
    """An Android browser without a URL_BARS entry could never type a credential (always site_unknown)."""
    import re

    kt = Path(__file__).parents[2] / "clients/android/app/src/main/java/com/aston4215/clark/control/Nodes.kt"
    block = re.search(r"val URL_BARS =\s+mapOf\((.*?)\)\n", kt.read_text(encoding="utf-8"), re.DOTALL).group(1)
    keys = set(re.findall(r'"([^"]+)" to "\1:id/', block))
    assert {b for b in c.BROWSERS if not b.endswith(".exe")} == keys


def test_resolve_missing_part_names_it(monkeypatch):
    kept = {c.KEY_PREFIX + "bank": c.dump(c.Entry(user="u"))}
    monkeypatch.setattr(c.keyring, "get_password", lambda svc, name: kept.get(name))
    assert c.resolve("bank", "user", 0) == "u"
    with pytest.raises(c.CredentialError, match="'bank' has no password"):
        c.resolve("bank", "password", 0)
    with pytest.raises(c.CredentialError, match="no stored credential 'nope'"):
        c.resolve("nope", "user", 0)
