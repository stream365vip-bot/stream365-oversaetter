"""Fælles opsætning for testene.

8.12.2026 (kombination A): driften beder om svar som "nr|tekst" (COMPACT_FORMAT=true). De ældre test har falske
klienter, der genkender oversættelseskaldet på den uændrede systeminstruks og svarer med JSON. Derfor beholdes
systeminstruksen uændret i dem (parse_compact læser også JSON). Test af selve kompakt-formatet bruger mærket
@pytest.mark.kompakt og får den rigtige instruks.
"""

import pytest


def pytest_configure(config):
    config.addinivalue_line("markers", "kompakt: brug den rigtige kompakt-instruks i driften")
    config.addinivalue_line("markers", "laesetid: brug tegnbudget-reglen i driften (READING_BUDGET)")


@pytest.fixture(autouse=True)
def _keep_json_system(request, monkeypatch):
    if request.node.get_closest_marker("kompakt") is None:
        import oversaetter.direct as direct

        monkeypatch.setattr(direct, "compact_system", lambda system: system)


@pytest.fixture(autouse=True)
def _no_budget_rule(request, monkeypatch):
    """9.12.2026 (V3b): tegnbudget-reglen ændrer systeminstruksen, som de ældre falske klienter genkender."""
    if request.node.get_closest_marker("laesetid") is None:
        import oversaetter.direct as direct

        monkeypatch.setattr(direct, "reading_extras", lambda cfg: ())
