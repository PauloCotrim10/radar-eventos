"""Filtro de REGIME DO MERCADO (SPY) para as entradas em ações — pedido do utilizador 2026-12-02.

"Trades apenas na direção da tendência da ação E da tendência do mercado: se o mercado não estiver na mesma direção,
muito provavelmente não há combustível para continuar a tendência."

Base empírica: breadth_spy_3anos_2026-12-02.xlsx (S&P 500, 752 sessões, 01/12/2023–01/12/2026):
  · SPY só positivo NÃO chega — em 23% desses dias a maioria das ações desce (28% em 2026: ralis estreitos).
  · SPY ≥ +0,5% → a maioria das ações sobe em 3 de cada 4 dias (mediana ≈ 63% a subir).
  · SPY ≥ +1,0% → 9 em cada 10 dias (≈ 74%).
  · SPY ≤ −0,7% → a maioria DESCE em 3 de cada 4 dias; ≤ −1,0% → 9 em cada 10.
  · As ações que a carteira negoceia têm beta 2–3× (mediana do S&P 0,73): amplificam o dia do mercado.

Regra (configurável em config.yaml → market_regime):
  LONG  só se  tendência diária do SPY = ALTA  (fecho > MM20 a subir e > MM50)  E  SPY no dia ≥ +0,5%.
  SHORT só se  tendência diária do SPY = BAIXA (fecho < MM20 a descer e < MM50)  E  SPY no dia ≤ −0,7%.
O "dia" é a variação do SPY face ao fecho da sessão anterior, no momento da verificação (as verificações ao longo do
dia apanham o mercado quando ele aquece). Não foi validado em backtest como regra de entrada — a folha mede amplitude
no próprio dia, não o seguimento nos dias seguintes; fica registado no diagnóstico para avaliação.
"""

from __future__ import annotations

from dataclasses import dataclass, field

DEFAULTS = {"enabled": True, "long_min_day": 0.005, "short_max_day": -0.007, "require_trend": True}


@dataclass
class Regime:
    trend: str                       # ALTA | BAIXA | LATERAL | ? (sem dados)
    day: float | None                # variação do SPY hoje (fração)
    price: float | None = None
    ma20: float | None = None
    ma50: float | None = None
    cfg: dict = field(default_factory=lambda: dict(DEFAULTS))

    def allows(self, direction: str) -> tuple[bool, str]:
        c = {**DEFAULTS, **(self.cfg or {})}
        if not c.get("enabled", True):
            return True, "filtro de mercado desligado"
        txt = self.describe()
        if self.day is None or self.trend == "?":
            return False, f"{txt} — sem dados do SPY: não entra (na dúvida, fica de fora)"
        if direction == "long":
            if c.get("require_trend", True) and self.trend != "ALTA":
                return False, f"{txt} — mercado não está em tendência de ALTA"
            if self.day < float(c["long_min_day"]):
                return False, f"{txt} — SPY abaixo de {float(c['long_min_day']):+.1%} hoje (sem amplitude)"
            return True, txt
        if c.get("require_trend", True) and self.trend != "BAIXA":
            return False, f"{txt} — mercado não está em tendência de BAIXA"
        if self.day > float(c["short_max_day"]):
            return False, f"{txt} — SPY acima de {float(c['short_max_day']):+.1%} hoje"
        return True, txt

    def describe(self) -> str:
        day = f"{self.day:+.2%}" if self.day is not None else "?"
        mas = (f" (preço {self.price:.2f}, MM20 {self.ma20:.2f}, MM50 {self.ma50:.2f})"
               if self.price and self.ma20 and self.ma50 else "")
        return f"SPY {self.trend} hoje {day}{mas}"


def daily_trend(closes: list[float]) -> tuple[str, float | None, float | None]:
    """ALTA: fecho > MM20 a subir (vs 5 sessões) e > MM50 · BAIXA: o espelho · senão LATERAL. < 55 fechos → '?'."""
    if not closes or len(closes) < 55:
        return "?", None, None
    c = closes[-1]
    m20, m20p, m50 = sum(closes[-20:]) / 20, sum(closes[-25:-5]) / 20, sum(closes[-50:]) / 50
    if c > m20 and m20 > m20p and c > m50:
        return "ALTA", m20, m50
    if c < m20 and m20 < m20p and c < m50:
        return "BAIXA", m20, m50
    return "LATERAL", m20, m50


def evaluate(prev_closes: list[float], price: float | None, cfg: dict | None = None) -> Regime:
    """prev_closes: fechos diários do SPY até à sessão ANTERIOR (cronológico); price: preço do SPY agora.
    A tendência usa os fechos anteriores + o preço atual como fecho provisório de hoje."""
    cfg = {**DEFAULTS, **(cfg or {})}
    if not prev_closes or not price:
        return Regime("?", None, price, cfg=cfg)
    trend, m20, m50 = daily_trend(list(prev_closes) + [float(price)])
    return Regime(trend, float(price) / float(prev_closes[-1]) - 1, float(price), m20, m50, cfg)
