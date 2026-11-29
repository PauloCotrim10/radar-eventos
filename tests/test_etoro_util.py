"""Negociabilidade na eToro: tickers inexistentes ficam de fora; 2x se possível, senão 1x (risco igual)."""

from __future__ import annotations

import pytest

from radar.trading.etoro_util import choose, margin_for, tradable

ALL = [{"direction": "long", "settlementType": "real", "leverageValues": [1]},
       {"direction": "long", "settlementType": "cfd", "leverageValues": [2, 5]},
       {"direction": "short", "settlementType": "cfd", "leverageValues": [1, 2]}]


def test_choose_prefers_2x_then_1x_then_real():
    assert choose(ALL, "long") == (2, "cfd") and choose(ALL, "short") == (2, "cfd")
    assert choose([{"direction": "short", "settlementType": "cfd", "leverageValues": [1]}], "short") == (1, "cfd")
    assert choose([{"direction": "long", "settlementType": "real", "leverageValues": [1]}], "long") == (1, "real")
    assert choose([{"direction": "long", "settlementType": "real", "leverageValues": [1]}], "short") is None


class Fake:
    def instrument_id(self, s):
        return {"DV": 1, "PEN": 2, "SMALL": 3}.get(s)          # BOW / IQMX não existem na eToro

    def eligibility(self, symbols):
        out = {s: {"allowOpenPosition": True, "leverageConfigs": [{"direction": "long", "settlementType": "real",
                                                                     "leverageValues": [1]}]} for s in symbols}
        out["DV"]["leverageConfigs"] = ALL
        out["PEN"]["leverageConfigs"] = ALL[:2]
        return out


def test_tradable_moves_on_and_falls_back():
    t = tradable(Fake(), ["DV", "BOW", "PEN", "IQMX", "SMALL"])
    assert set(t) == {"DV", "PEN", "SMALL"}                               # BOW/IQMX: passa ao próximo
    assert t["DV"] == {"long": (2, "cfd"), "short": (2, "cfd")}
    assert t["PEN"] == {"long": (2, "cfd")}                                # sem short
    assert t["SMALL"] == {"long": (1, "real")}                             # sem 2x → 1x (ação real)


def test_same_risk_at_1x_and_2x():
    m2, m1 = margin_for(88_450, 0.005, 2, 0.10), margin_for(88_450, 0.005, 1, 0.10)
    assert m2 == pytest.approx(2211.25) and m1 == pytest.approx(4422.5)
    assert m2 * 2 * 0.10 == pytest.approx(m1 * 1 * 0.10)                 # perda no stop igual (0,5% do capital)
