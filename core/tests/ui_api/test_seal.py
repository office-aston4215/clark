import base64

from clark.common.config import KEYRING_SERVICE
from clark.ui_api import seal


def test_the_key_is_made_once_and_kept():
    store = {}
    get = lambda service, name: store.get((service, name))
    set_ = lambda service, name, value: store.__setitem__((service, name), value)
    first = seal.public_key(get, set_)
    assert len(base64.b64decode(first)) == 32
    assert list(store) == [(KEYRING_SERVICE, seal.ENTRY)]
    assert seal.public_key(get, set_) == first  # the stored private key, not a new one
    assert store[KEYRING_SERVICE, seal.ENTRY] != first  # the private key is what is stored
