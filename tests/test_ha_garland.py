"""Exercise real light actions using an acknowledged TYPE2 test controller."""
import asyncio
import math
import pytest

pytest.importorskip("homeassistant")
pytest.importorskip("pytest_homeassistant_custom_component")
from custom_components.ideal_led.garland import CHASE, PRESETS, RAINBOW, SHIFT, SPECTRUM, spectrum, spectrum_frames
from test_ha_gallery import LIGHT
from test_ha_paint import FakeLight, _setup, _stop, auto_enable_custom_integrations  # noqa: F401

ADVERT = {0x5254: bytes.fromhex("006110000601022700c800c8")}


def test_spectrum():
    pixels = spectrum(200, 50)
    assert len(set(pixels)) == 46
    assert sum(map(any, pixels)) == 146
    for i, rgb in enumerate(pixels, 1):
        assert any(rgb) == (math.gcd(i, 30) > 1)
        for channel, prime in zip(rgb, (2, 3, 5)):
            assert channel == round(127 * sum(i % prime**k == 0 for k in range(1, 8)) / 7)
    for mtu in (23, 247):
        for step in (0, 1, 199, 200):
            frames = spectrum_frames(pixels, step, mtu)
            assert all(len(f) <= mtu - 3 for f in frames)
            data = b"".join(f[2:1 + f[0]] for f in frames)
            assert len(data) == 1400
            for i in range(200):
                assert data[7*i:7*i+7] == b"\x00\x01" + pixels[i-step] + b"\x02\x64"


async def switch(hass, action="turn_on", **args):
    await hass.services.async_call("light", action, dict(entity_id=LIGHT, **args), blocking=True)


async def test_garland_commands(hass):
    fake = FakeLight(mtu=247)
    entry, strip, patches = await _setup(hass, ADVERT, fake)
    try:
        assert set(PRESETS) <= set(hass.states.get(LIGHT).attributes["effect_list"])
        await switch(hass, effect=CHASE)
        assert fake.cmd_packets(b"MULT")[-1][:11] == bytes.fromhex("0a4d554c54070164020732")
        assert next(d for k, d in fake.writes if k=="col")[:23] == bytes.fromhex(
            "1600 7f0000 7f5100 7f7f00 007f00 00007f 7f007f 7f7f7f")
        assert strip._stream is None
        fake.clear()
        await switch(hass, effect=SPECTRUM)
        assert len(fake.bulk_runs()) == 200
        assert strip._stream is None
        assert hass.states.get(LIGHT).attributes["effect"] == SPECTRUM
        await switch(hass, effect=SHIFT)
        assert strip._stream
        fake.clear()
        async with asyncio.timeout(4):
            while not fake.cmd_packets(b"DTARTCY"):
                await asyncio.sleep(.05)
        shifted = [run[2:5] for run in fake.bulk_runs()]
        assert shifted == spectrum(200, 50)[-1:] + spectrum(200, 50)[:-1]
        await switch(hass, effect=RAINBOW)
        await asyncio.sleep(0.22)
        assert len(fake.cmd_packets(b"SGLS")) >= 2
        assert all(p[9:12] == p[12:15] and p[15] == 50 for p in fake.cmd_packets(b"SGLS"))
        await switch(hass, "turn_off")
        assert strip._stream is None
        fake.clear()
        await asyncio.sleep(0.12)
        assert not fake.writes
        await switch(hass)
        assert strip._stream
        await switch(hass, effect="Effect 07")
        assert strip._stream is None
        assert fake.cmd_packets(b"MULT")[-1][6] == 0
        await switch(hass, effect=SHIFT)
        assert await hass.config_entries.async_unload(entry.entry_id)
        assert strip._stream is None
    finally:
        strip.halt_garland()
        _stop(patches)
