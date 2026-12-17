# Modelo SMC do Justin Bennett — regras mecânicas (resumo próprio)

Fonte: vídeos públicos do canal @JustinBennettfx (modelo de entrada completo, fair value gaps,
varredura de liquidez), lidos em 2026-12-15. Resumo por palavras nossas para codificar e testar;
não é cópia do material.

## Estrutura (gráfico de 1 h)
- Topos/fundos de swing; só **fechos** contam (pavios não).
- **BOS** = fecho para além do último topo (fundo) de swing a favor da tendência; **CHoCH** = o mesmo contra a
  tendência (muda a tendência).
- Topo/fundo **externo** = o extremo da perna que levou ao BOS/CHoCH; o resto dentro da perna é interno (ignorar).

## Zona de interesse
- Mede-se a perna de deslocamento (do topo externo ao novo fundo, ou ao contrário).
- **Premium/discount**: só compras abaixo dos 50% da perna, só vendas acima. **OTE** = 62%–79% de retração.
- Opcional: fair value gaps (padrão de 3 velas) dentro da zona, a favor da tendência, que tenham provocado o
  BOS/CHoCH, em discount/premium, e de uso único.

## Entrada (gráfico de 5 ou 15 min)
- Com o preço na OTE, esperar um **CHoCH no tempo gráfico curto** a favor da tendência de 1 h (fecho para além do
  último topo/fundo da correção). Alternativa: **varredura de liquidez** (pavio para além de um topo/fundo de
  15 min, depois fecho para além do fundo/topo que a provocou).
- Entrar na confirmação.

## Stop e alvos
- Stop no nível que invalida a ideia: para além do extremo da correção (o topo/fundo antes do CHoCH curto).
- Alvo 1 = o extremo da perna (fundo/topo externo); alvo 2 = liquidez mais longe (fundos/topos iguais).
- Mínimo ~3R até ao alvo; metade sai no alvo 1.

## Partes subjetivas (não codificáveis à letra)
- Escolher entre entrar na confirmação ou esperar recuo para um FVG; "contexto" de tempo gráfico maior;
  qual liquidez é o alvo 2.
