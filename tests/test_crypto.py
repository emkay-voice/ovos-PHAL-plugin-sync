import pytest

from ovos_phal_plugin_sync import crypto


def test_round_trip_and_only_noise_outside():
    s = crypto.new_secret()
    plain = ("three workouts this morning " * 50).encode()
    sealed = crypto.seal(s, plain)
    assert crypto.unseal(s, sealed) == plain
    assert b"workouts" not in sealed
    assert crypto.seal(s, plain) != sealed          # a new nonce every time


def test_another_secret_or_a_changed_byte_is_refused():
    s = crypto.new_secret()
    sealed = bytearray(crypto.seal(s, b"hello"))
    with pytest.raises(crypto.SealError):
        crypto.unseal(crypto.new_secret(), bytes(sealed))
    sealed[20] ^= 1
    with pytest.raises(crypto.SealError):
        crypto.unseal(s, bytes(sealed))
    with pytest.raises(crypto.SealError):
        crypto.unseal(s, b"\x02" + bytes(sealed[1:]))


def test_group_id_is_stable_and_says_nothing():
    s = crypto.new_secret()
    assert crypto.group_id(s) == crypto.group_id(s) != crypto.group_id(crypto.new_secret())
    assert s[:16] not in crypto.group_id(s)
