MODEL (
    name marts.peers_compared,
    kind VIEW
);

-- The peers each industry's comparison takes its median over, one row per industry and peer:
-- those with a multiple on the industry's basis (marts.peer_multiples' value), so neither
-- excluded nor at a loss. marts.peer_valuation takes the median over these rows, and
-- marts.peer_sensitivity leaves each of them out in turn.
SELECT industry, symbol, name, value
FROM marts.peer_multiples
WHERE value IS NOT NULL
