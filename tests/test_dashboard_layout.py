"""Offline contracts between the dashboard markup, script and static routes."""
from html.parser import HTMLParser
from pathlib import Path
import re
from urllib.parse import unquote, urljoin, urlsplit
from xml.etree.ElementTree import Element, SubElement

import pytest


ROOT = Path(__file__).resolve().parents[1] / "dashboard"
ORIGIN = "http://localhost/"


class DashboardParser(HTMLParser):
    """Keep enough structure to inspect labels and individual select options."""

    def __init__(self):
        super().__init__()
        self.stack = [Element("document")]

    def handle_starttag(self, tag, attrs):
        node = SubElement(self.stack[-1], tag, dict(attrs))
        if tag not in "area base br col embed hr img input link meta param source track wbr".split():
            self.stack.append(node)

    def handle_endtag(self, tag):
        for i in range(len(self.stack) - 1, 0, -1):
            if self.stack[i].tag == tag:
                del self.stack[i:]
                break

    def handle_data(self, data):
        node = self.stack[-1]
        node.text = (node.text or "") + data


@pytest.fixture(scope="module")
def page():
    parser = DashboardParser()
    parser.feed((ROOT / "index.html").read_text(encoding="utf-8"))
    parser.close()
    return parser.stack[0]


def test_unique_ids_and_resolvable_navigation(page):
    ids = [node.get("id") for node in page.iter() if "id" in node.attrib]
    assert all(ids)
    assert len(set(ids)) == len(ids), [key for key in set(ids) if ids.count(key) > 1]
    targets = set()
    for link in page.iter("a"):
        url = urlsplit(urljoin(ORIGIN, link.get("href", "")))
        if url.netloc == "localhost" and url.path == "/" and url.fragment:
            targets.add(unquote(url.fragment))
    assert targets and targets <= set(ids)
    for node in page.iter():
        for attr in ("aria-controls", "aria-labelledby", "for"):
            assert set(node.get(attr, "").split()) <= set(ids), node.attrib


def test_styles_and_scripts_use_local_dashboard_routes(page):
    styles = [n.get("href") for n in page.iter("link") if "stylesheet" in n.get("rel", "").split()]
    scripts = [n.get("src") for n in page.iter("script") if "src" in n.attrib]
    for urls, suffix in ((styles, "css"), (scripts, "js")):
        assert len(urls) == 2 and all(urls)
        for value, name in zip(urls, ("app", "paper")):
            route = f"/{name}.{suffix}"
            url = urlsplit(urljoin(ORIGIN, value))
            assert (url.scheme, url.netloc, url.path) == ("http", "localhost", route)
        assert (ROOT / route.lstrip("/")).is_file()


def test_workspace_and_quote_controls(page):
    nodes = {n.get("id"): n for n in page.iter() if n.get("id")}
    assert {
        "forecast-panel", "forecast-list", "forecast-status", "strategy-panel", "strategy-data",
        "x-panel", "x-accounts", "x-state", "audit-panel", "audit-content", "market-rows",
        "positions", "books", "event-list", "candidate-list", "portfolio-ledger", "paper-panel",
    } <= nodes.keys()
    for key in ("market-search", "forecast-search"):
        assert nodes[key].tag == "input" and nodes[key].get("type", "text") in ("search", "text")
    assert nodes["forecast-instrument"].tag == "select"
    for key, values in {
        "market-filter": {"all", "spot", "perp"},
        "forecast-horizon": {"5m", "15m", "1h", "2h"},
        "forecast-sort": {"change", "name"},
    }.items():
        assert nodes[key].tag == "select"
        assert values <= {option.get("value") for option in nodes[key].iter("option")}


def test_filter_and_navigation_controls_have_accessible_names_and_state(page):
    tabs = [n for n in page.iter() if "data-tab" in n.attrib]
    assert {node.get("data-tab") for node in tabs} == {
        "overview", "signals", "best", "paper", "audit", "insights", "quotes", "favorites",
        "markets", "events", "candidates", "x",
    }
    assert [n.get("data-tab") for n in tabs if n.get("aria-current") == "page"] == ["overview"]
    filters = [n for n in page.iter("button") if "data-filter" in n.attrib]
    assert {"all", "perpetual", "spot", "favorites"} <= {n.get("data-filter") for n in filters}
    assert [n.get("data-filter") for n in filters if n.get("aria-pressed") == "true"] == ["all"]
    for button in filters + [node for node in tabs if node.tag == "button"]:
        assert button.get("aria-pressed") in ("true", "false")
    for button in page.iter("button"):
        name = button.get("aria-label") or button.get("aria-labelledby") or "".join(button.itertext())
        assert name.strip(), button.attrib


def test_each_workspace_has_a_button_and_only_the_portfolio_starts_visible(page):
    main = page.find(".//main")
    sections = {node.get("id") for node in main.findall("section")}
    buttons = page.findall(".//nav/button[@data-tab]")
    targets = {b.get("data-tab"): b.get("aria-controls") for b in buttons}
    assert len(targets) == len(buttons) == len(sections) + 1
    assert set(targets.values()) == sections
    assert targets["favorites"] == targets["quotes"] == "forecast-panel"
    assert targets["best"] == "best-panel"
    assert page.find(".//section[@id='best-panel']//div[@id='best-list']") is not None
    assert targets["signals"] == "signals-panel"
    assert targets["overview"] == "strategy-panel"
    assert [b.get("data-tab") for b in buttons if b.get("aria-pressed") == "true"] == ["overview"]
    assert all(b.find("span[@class='nav-label']").text.strip() for b in buttons)
    assert not page.findall(".//nav/a")


def test_sidebar_and_header_both_have_accessible_desktop_toggles(page):
    sidebar = page.find(".//aside[@id='rail']/button[@id='sidebar-toggle']")
    header = page.find(".//header/button[@id='rail-toggle']")
    for button in (sidebar, header):
        assert button is not None
        assert button.get("type") == "button"
        assert button.get("aria-controls") == "rail"
        assert button.get("aria-expanded") == "true"
        assert button.get("aria-label") == button.get("title") == "Свернуть меню"
    assert sidebar.find("span").text == sidebar.get("aria-label")
    mobile = page.find(".//header/button[@id='menu']")
    assert mobile.get("aria-controls") == "rail"
    assert mobile.get("aria-expanded") == "false"
    assert page.find(".//aside[@id='rail']//button[@id='menu-close']") is not None


def test_strategy_signals_and_trend_observations_have_separate_controls(page):
    panel = page.find(".//section[@id='signals-panel']")
    controls = {b.get("data-signals"): b.get("aria-controls") for b in panel.iter("button")}
    assert controls == {"balanced": "signal-data", "dual": "signal-data",
                        "cautious": "signal-data", "adaptive": "signal-data", "market": "trend-data"}
    for key in ("signal-data", "trend-data"):
        assert "hidden" in panel.find(f".//div[@id='{key}']").attrib
    assert panel.find(".//div[@id='signal-data']/div/div[@id='signal-list']") is not None
    assert panel.find(".//div[@id='trend-data']/div[@id='trend-list']") is not None


def test_calendar_is_the_primary_view_and_prices_have_no_legacy_signal_source(page):
    nodes = {node.get("id"): node for node in page.iter() if "id" in node.attrib}
    visible = [s for s in nodes["overview"].findall("section") if "hidden" not in s.attrib]
    assert [node.get("id") for node in visible] == ["strategy-panel"]
    assert nodes["strategy-status"].get("role") == "status"
    assert "hidden" in nodes["strategy-data"].attrib
    controls = {n.get("data-portfolio"): n for n in page.iter("button") if n.get("data-portfolio")}
    assert set(controls) == {"balanced", "dual", "cautious", "adaptive"}
    assert controls["balanced"].get("aria-pressed") == "true"
    assert controls["dual"].get("aria-pressed") == "false"
    assert controls["cautious"].get("aria-pressed") == "false"
    assert controls["cautious"].text == "Умеренный"
    assert controls["adaptive"].get("aria-pressed") == "false"
    assert controls["adaptive"].text == "Адаптивный"
    script = (ROOT / "app.js").read_text(encoding="utf-8")
    assert "/api/strategy" in script and "/api/snapshot" in script
    for legacy in ("/api/best", "/api/forecasts", "/api/signal-audit", "/api/event-ai"):
        assert legacy not in script
    for target in re.findall(r"""\$\(['"]([\w-]+)['"]\)""", script):
        if target != "pointer":  # SVG crosshair, added by drawChart
            assert target in nodes
