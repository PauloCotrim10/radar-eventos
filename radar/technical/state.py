"""Estado de mercado de cada ticker, por escala temporal — o passo que vem ANTES de qualquer estratégia.

Pedido do utilizador (2026-11-29): "antes de aplicar a estratégia, confirmar se o ticker está em consolidação,
tendência de alta ou de baixa, e a escala temporal correta desse movimento; só depois aplicar a estratégia".

Para cada escala n ∈ {20 (curta), 60 (média), 200 (longa)} sessões, com dados até ao fecho da barra (causal):
- força da tendência z_n = ln(C_t / C_{t−n}) / (σ · √n), σ = desvio-padrão dos retornos log diários das últimas
  max(n, 60) sessões. Num passeio aleatório z ~ N(0,1): é uma medida da tendência em unidades de ruído, comparável
  entre escalas e entre ações (um +20% numa ação calma é tendência; numa ação volátil pode ser ruído).
- compressão r_n = (máx. das máximas − mín. das mínimas em n) / (C_t · σ · √n). Num passeio aleatório a amplitude
  esperada é ≈ 1,6–2,5; abaixo de RANGE_MAX o preço está "preso" numa faixa.

Estado por escala (limiares pré-registados, não otimizados):
- UP:    z ≥ Z_TREND e fecho > SMA_n e SMA_n a subir (vs há n/4 sessões)
- DOWN:  z ≤ −Z_TREND e fecho < SMA_n e SMA_n a descer
- RANGE: |z| ≤ Z_FLAT e r ≤ RANGE_MAX
- TRANSITION: o resto (indefinido — a paciência manda esperar)

Escala dominante ("a escala correta do movimento"): entre as escalas em tendência (UP/DOWN), a de maior |z|; se
nenhuma estiver em tendência e alguma estiver em RANGE, a RANGE mais longa; senão nenhuma.
"""

from __future__ import annotations

import polars as pl

SCALES = {"s": 20, "m": 60, "l": 200}
Z_TREND, Z_FLAT, RANGE_MAX = 1.5, 0.5, 2.0
STATE_VERSION = "state-v1"


def add_state(f: pl.DataFrame) -> pl.DataFrame:
    by = lambda e: e.over("ticker", order_by="date")  # noqa: E731
    f = f.sort("ticker", "date").with_columns(_lr=by(pl.col("close").log().diff()))
    cols = []
    for k, n in SCALES.items():
        sig = by(pl.col("_lr").rolling_std(max(n, 60)))
        z = by(pl.col("close").log() - pl.col("close").log().shift(n)) / (sig * (n ** 0.5))
        rng = by(pl.col("high").rolling_max(n) - pl.col("low").rolling_min(n)) / (pl.col("close") * sig * (n ** 0.5))
        sma = by(pl.col("close").rolling_mean(n))
        sma_prev = by(pl.col("close").rolling_mean(n).shift(max(1, n // 4)))
        f = f.with_columns(**{f"z_{k}": z, f"rr_{k}": rng, f"_sma_{k}": sma, f"_smap_{k}": sma_prev})
        st = (pl.when((pl.col(f"z_{k}") >= Z_TREND) & (pl.col("close") > pl.col(f"_sma_{k}"))
                      & (pl.col(f"_sma_{k}") > pl.col(f"_smap_{k}"))).then(pl.lit("UP"))
              .when((pl.col(f"z_{k}") <= -Z_TREND) & (pl.col("close") < pl.col(f"_sma_{k}"))
                    & (pl.col(f"_sma_{k}") < pl.col(f"_smap_{k}"))).then(pl.lit("DOWN"))
              .when((pl.col(f"z_{k}").abs() <= Z_FLAT) & (pl.col(f"rr_{k}") <= RANGE_MAX)).then(pl.lit("RANGE"))
              .when(pl.col(f"z_{k}").is_null()).then(pl.lit(None, pl.Utf8))
              .otherwise(pl.lit("TRANSITION")))
        f = f.with_columns(**{f"state_{k}": st})
        cols += [f"_sma_{k}", f"_smap_{k}"]
    # escala dominante
    trend_abs = {k: pl.when(pl.col(f"state_{k}").is_in(["UP", "DOWN"])).then(pl.col(f"z_{k}").abs()).otherwise(-1.0)
                 for k in SCALES}
    best = pl.max_horizontal(*trend_abs.values())
    dom = pl.lit(None, pl.Utf8)
    for k in SCALES:                                   # a última que empata ganha (a mais longa)
        dom = pl.when((trend_abs[k] == best) & (best > 0)).then(pl.lit(k)).otherwise(dom)
    rng_dom = pl.lit(None, pl.Utf8)
    for k in SCALES:
        rng_dom = pl.when(pl.col(f"state_{k}") == "RANGE").then(pl.lit(k)).otherwise(rng_dom)
    f = f.with_columns(dom_scale=pl.when(best > 0).then(dom).otherwise(rng_dom))
    f = f.with_columns(dom_state=pl.when(pl.col("dom_scale") == "s").then(pl.col("state_s"))
                       .when(pl.col("dom_scale") == "m").then(pl.col("state_m"))
                       .when(pl.col("dom_scale") == "l").then(pl.col("state_l")))
    return f.drop("_lr", *cols)


# ------------------------------------------------------------------ que estado cada estratégia exige
# Pré-registado a partir da lógica de cada estratégia (não dos resultados):
#   rompimentos → saem de uma CONSOLIDAÇÃO curta/média, com a tendência longa a favor (ou pelo menos não contra);
#   pullbacks → só dentro de uma tendência de ALTA na escala da média que usam;
#   reversão à média → tendência longa de ALTA (comprar fraqueza num mercado forte), nunca em baixa média;
#   spring de Wyckoff → faixa (RANGE) média, sem baixa longa;
#   momentum transversal → ALTA longa;
#   eventos → esperar (até 20 sessões) que o ticker esteja em ALTA curta ou média, sem baixa longa.
def _not(k: str, s: str) -> pl.Expr:
    return pl.col(f"state_{k}").fill_null("NA") != s


STATE_RULES: dict[str, pl.Expr] = {
    # estado na barra ANTERIOR ao sinal para os rompimentos (a consolidação tem de existir antes do rompimento)
    "TA007_HIGH_20D": pl.col("prev_state_s").is_in(["RANGE"]) | pl.col("prev_state_m").is_in(["RANGE"]),
    "TA012_VCP": (pl.col("prev_state_s") == "RANGE") & (pl.col("state_l") == "UP"),
    "TA027_EMA21_BOUNCE": (pl.col("state_m") == "UP") & _not("l", "DOWN"),
    "TA029_10W_MA_BOUNCE": pl.col("state_l") == "UP",
    "TA046_RSI2_REVERSAL": (pl.col("state_l") == "UP") & _not("m", "DOWN"),
    "TA065_WYCKOFF_SPRING": (pl.col("prev_state_m") == "RANGE") & _not("l", "DOWN"),
    "TA082_FIB_618_BOUNCE": (pl.col("state_m") == "UP") & _not("l", "DOWN"),
    "TA086_CROSS_SECTIONAL_MOMENTUM": pl.col("state_l") == "UP",
}
EVENT_STATE = (pl.col("state_s").is_in(["UP"]) | pl.col("state_m").is_in(["UP"])) & _not("l", "DOWN")
EVENT_WAIT = 20   # sessões de paciência depois do evento


def with_prev_state(f: pl.DataFrame) -> pl.DataFrame:
    by = lambda e: e.over("ticker", order_by="date")  # noqa: E731
    return f.with_columns(**{f"prev_state_{k}": by(pl.col(f"state_{k}").shift(1)) for k in SCALES})


def filter_by_state(signals: pl.DataFrame, f: pl.DataFrame) -> pl.DataFrame:
    """Mantém só os sinais cujo ticker está, no fecho do dia do sinal, no estado exigido pela estratégia."""
    st = f.select("ticker", "date", *[c for c in f.columns if c.startswith(("state_", "prev_state_"))])
    j = signals.join(st, on=["ticker", "date"], how="left")
    keep = [j.filter(pl.col("strategy_id") == sid).filter(rule.fill_null(False))
            for sid, rule in STATE_RULES.items()]
    out = pl.concat(keep, how="vertical_relaxed").select(signals.columns)   # estratégias sem regra ficam de fora
    return out.with_columns(strategy_id=pl.col("strategy_id") + "+STATE").sort("date", "strategy_id", "ticker")
