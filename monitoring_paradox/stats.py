"""Small, exact statistics for yes/no results. Standard library only."""

from math import comb, sqrt

Z = 1.959963984540054  # 95%


def wilson(yes: int, n: int) -> tuple[float, float]:
    """95% range for a rate."""
    if n == 0:
        return 0.0, 1.0
    p, z2 = yes / n, Z * Z
    middle = (p + z2 / (2 * n)) / (1 + z2 / n)
    half = Z * sqrt(p * (1 - p) / n + z2 / (4 * n * n)) / (1 + z2 / n)
    return max(0.0, middle - half), min(1.0, middle + half)


def difference(yes_a: int, n_a: int, yes_b: int, n_b: int) -> tuple[float, float, float]:
    """Rate a minus rate b, with a 95% range (Newcombe's method)."""
    if not n_a or not n_b:
        return 0.0, -1.0, 1.0
    a, b = yes_a / n_a, yes_b / n_b
    (low_a, high_a), (low_b, high_b) = wilson(yes_a, n_a), wilson(yes_b, n_b)
    gap = a - b
    return (gap, gap - sqrt((a - low_a) ** 2 + (high_b - b) ** 2), gap + sqrt((high_a - a) ** 2 + (b - low_b) ** 2))


def holm(values: list[float]) -> list[float]:
    """Correct p values for running several tests (Holm's method). Same order as the input."""
    fixed, worst = [0.0] * len(values), 0.0
    for rank, i in enumerate(sorted(range(len(values)), key=lambda i: values[i])):
        worst = max(worst, min(1.0, values[i] * (len(values) - rank)))
        fixed[i] = worst
    return fixed


def fisher(yes_a: int, n_a: int, yes_b: int, n_b: int) -> float:
    """Two-sided Fisher exact test: how often chance alone gives a gap at least this unusual."""
    total, yes = n_a + n_b, yes_a + yes_b
    ways = {k: comb(n_a, k) * comb(n_b, yes - k) for k in range(max(0, yes - n_b), min(n_a, yes) + 1)}
    return min(1.0, sum(w for w in ways.values() if w <= ways[yes_a]) / comb(total, yes))
