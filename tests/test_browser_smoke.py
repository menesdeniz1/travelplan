"""Browser smoke test: the real UI in headless Chromium against the real server_v2 HTTP server.

What runs for real: ``server_v2.TravelPlanAPIHandler`` in a ``ThreadingTravelPlanServer`` on a free
port, request validation, ``TripPlanner`` -> ``RouteEngine`` (search, pricing, ranking), JSON
serialisation, and in the browser ``static/index.html`` + ``static/js/app.js`` (form reading, fetch,
``renderTripResults`` and the option cards).

What is replaced: the flight and ground providers are ``RecordReplay*Provider`` wrappers in replay
mode with no live provider behind them, fed from the recorded ``tests/golden/ath_prg`` calls (the same
recordings ``test_golden_routes.py`` uses). Unrecorded calls return empty results, so nothing goes to
the network. Replay was chosen over patching ``trip_planner.plan_trip`` with a canned dict because it
keeps the whole engine and the real result shape (legs with ``observed_at``, badges, risk, money
fields) in the path the browser renders. As a guard, outbound sockets from this process to anything
but loopback are refused and recorded, and the test fails if any were attempted. The page's external
assets (Google Fonts, Chart.js, Leaflet from unpkg/jsdelivr) are answered by ``route`` stubs.

This catches the class of bug where a render helper is missing or broken (Faz 0: ``formatObservedAt``
was never defined, so every result with a flight leg threw a ReferenceError): ``runTripSearch``
catches the error and logs it with ``console.error``, and the result cards never appear.

Chromium: the test is skipped when the Python ``playwright`` package or a launchable Chromium is
missing, unless ``TRAVELPLAN_REQUIRE_BROWSER=1`` (set in CI), which turns the skip into a failure.
``PLAYWRIGHT_CHROMIUM_EXECUTABLE`` points Playwright at a specific Chromium binary when the one
matching the installed package version is not present.
"""

import ipaddress
import os
import re
import socket
import threading

import pytest

REPO_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
GOLDEN_SCENARIO_DIR = os.path.join(REPO_DIR, "tests", "golden", "ath_prg")

REQUIRE_BROWSER_ENV = "TRAVELPLAN_REQUIRE_BROWSER"
CHROMIUM_EXECUTABLE_ENV = "PLAYWRIGHT_CHROMIUM_EXECUTABLE"

# Same scenario as tests/test_golden_routes.py "ath_prg"; 20 is the UI's default flight-search budget
SEARCH_ORIGIN = "Atina"
SEARCH_DESTINATION = "Prag"
SEARCH_DATE = "2026-11-12"

PAGE_TIMEOUT_MS = 15_000
SEARCH_TIMEOUT_MS = 90_000


def _browser_required() -> bool:
    return os.environ.get(REQUIRE_BROWSER_ENV, "").strip().lower() in ("1", "true", "yes", "on")


def _skip_or_fail(reason: str) -> None:
    if _browser_required():
        pytest.fail(f"{reason} ({REQUIRE_BROWSER_ENV}=1, so the browser test may not be skipped)")
    pytest.skip(reason)


@pytest.fixture(scope="module")
def chromium():
    try:
        from playwright.sync_api import Error as PlaywrightError
        from playwright.sync_api import sync_playwright
    except ImportError as e:
        _skip_or_fail(f"playwright Python package is not installed: {e}")

    manager = sync_playwright().start()
    launch_kwargs = {"headless": True}
    executable = os.environ.get(CHROMIUM_EXECUTABLE_ENV, "").strip()
    if executable:
        launch_kwargs["executable_path"] = executable
    try:
        browser = manager.chromium.launch(**launch_kwargs)
    except PlaywrightError as e:
        manager.stop()
        first_line = str(e).strip().splitlines()[0] if str(e).strip() else repr(e)
        _skip_or_fail(f"Chromium could not be launched: {first_line}")
    try:
        yield browser
    finally:
        browser.close()
        manager.stop()


def _is_loopback(address) -> bool:
    if not isinstance(address, tuple) or not address:
        return True  # AF_UNIX paths and other non-IP families stay local
    host = str(address[0])
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host.split("%", 1)[0]).is_loopback
    except ValueError:
        return False  # a hostname other than localhost would need DNS and the network


@pytest.fixture
def no_outbound_network(monkeypatch):
    """Refuse (and record) connections from this process to anything but loopback."""
    attempts = []
    real_connect = socket.socket.connect
    real_connect_ex = socket.socket.connect_ex

    def guarded_connect(sock, address):
        if not _is_loopback(address):
            attempts.append(address)
            raise OSError(f"browser smoke test: outbound connection to {address!r} blocked")
        return real_connect(sock, address)

    def guarded_connect_ex(sock, address):
        if not _is_loopback(address):
            attempts.append(address)
            raise OSError(f"browser smoke test: outbound connection to {address!r} blocked")
        return real_connect_ex(sock, address)

    monkeypatch.setattr(socket.socket, "connect", guarded_connect)
    monkeypatch.setattr(socket.socket, "connect_ex", guarded_connect_ex)
    return attempts


@pytest.fixture
def replay_server(monkeypatch, tmp_path, no_outbound_network):
    """server_v2 on a free loopback port, trip searches answered from recorded provider calls."""
    # Fixed EUR/TRY rate: /api/health and the engine must not ask the live FX sources
    monkeypatch.setenv("TRAVELPLAN_EUR_TRY", "54")

    import server_v2
    from travel_engine.observations import ObservationStore
    from travel_engine.replay import RecordReplayFlightProvider, RecordReplayGroundProvider
    from travel_engine.route_engine import RouteEngine
    from travel_engine.trip_planner import TripPlanner

    flights = RecordReplayFlightProvider(provider=None, storage_dir=GOLDEN_SCENARIO_DIR, mode="replay")
    ground = RecordReplayGroundProvider(provider=None, storage_dir=GOLDEN_SCENARIO_DIR, mode="replay")
    engine = RouteEngine(
        flights,
        ground,
        search_log=server_v2.search_log,
        max_parallel_searches=1,  # deterministic call order, as in test_golden_routes.py
        observations=ObservationStore(str(tmp_path / "observations.db")),
    )
    planner = TripPlanner(flights, route_engine=engine, search_log=server_v2.search_log)
    monkeypatch.setattr(server_v2, "route_engine", engine)
    monkeypatch.setattr(server_v2, "trip_planner", planner)

    httpd = server_v2.ThreadingTravelPlanServer(("127.0.0.1", 0), server_v2.TravelPlanAPIHandler)
    port = httpd.server_address[1]
    # The handler checks Origin against server_v2.PORT
    monkeypatch.setattr(server_v2, "PORT", port)
    thread = threading.Thread(target=httpd.serve_forever, name="browser-smoke-server", daemon=True)
    thread.start()
    try:
        yield {"url": f"http://127.0.0.1:{port}", "flights": flights, "ground": ground}
    finally:
        httpd.shutdown()
        httpd.server_close()
        thread.join(timeout=10)


# External scripts and stylesheets in static/index.html (Chart.js, Leaflet, Google Fonts) get an empty
# stub of the right type; app.js checks ``typeof L`` before using Leaflet and only draws Chart.js charts
# in the price-history view. Every other external request is aborted.
_EXTERNAL_STUBS = {
    "script": "application/javascript",
    "stylesheet": "text/css",
}


def test_trip_search_renders_result_cards(chromium, replay_server, no_outbound_network):
    base_url = replay_server["url"]
    console_errors = []
    page_errors = []
    external_requests = []

    context = chromium.new_context(locale="tr-TR", timezone_id="Europe/Istanbul")
    try:
        def handle_route(route):
            url = route.request.url
            if url.startswith(base_url + "/"):
                route.continue_()
                return
            external_requests.append(url)
            content_type = _EXTERNAL_STUBS.get(route.request.resource_type)
            if content_type:
                route.fulfill(status=200, content_type=content_type, body="/* stubbed by test_browser_smoke */")
            else:
                route.abort()

        context.route("**/*", handle_route)
        page = context.new_page()
        page.set_default_timeout(PAGE_TIMEOUT_MS)
        page.on(
            "console",
            lambda msg: console_errors.append(f"{msg.text} @ {msg.location}") if msg.type == "error" else None,
        )
        page.on("pageerror", lambda exc: page_errors.append(str(exc)))

        response = page.goto(base_url + "/", wait_until="load")
        assert response is not None and response.ok, f"index page did not load: {response and response.status}"
        page.wait_for_load_state("networkidle")
        assert not page_errors, f"uncaught exceptions on page load: {page_errors}"
        assert not console_errors, f"console errors on page load: {console_errors}"

        page.fill("#tpOrigin", SEARCH_ORIGIN)
        page.fill("#tpDestination", SEARCH_DESTINATION)
        page.fill("#tpDateStart", SEARCH_DATE)
        with page.expect_response(lambda r: "/api/trip-search" in r.url, timeout=SEARCH_TIMEOUT_MS) as search:
            page.click("#btnTripSearch")
        assert search.value.status == 200, f"/api/trip-search answered {search.value.status}: {search.value.text()}"
        payload = search.value.json()
        flight_legs = [
            leg
            for opt in payload.get("options") or []
            for leg in opt.get("legs") or []
            if leg.get("type") == "flight"
        ]
        assert flight_legs, "the replayed search returned no option with a flight leg; the scenario no longer covers flight cards"

        # Either the cards render or runTripSearch shows its error box; wait for whichever comes first
        page.wait_for_selector("#tripResults .tp-card, #tripResults .tp-error", timeout=SEARCH_TIMEOUT_MS)
        error_box = page.locator("#tripResults .tp-error")
        assert error_box.count() == 0, f"trip results show an error: {error_box.first.inner_text()}"
        assert not page_errors, f"uncaught exceptions after the search: {page_errors}"
        assert not console_errors, f"console errors after the search: {console_errors}"

        cards = page.locator("#tripResults .tp-card")
        assert cards.count() >= 1
        assert cards.first.is_visible()
        price_text = cards.first.locator(".tp-price").first.inner_text().strip()
        assert re.search(r"\d", price_text), f"first option card has no price: {price_text!r}"

        # Transitous attribution line: shown only when a leg came from Transitous (the recording has none)
        has_transitous = any(
            str(leg.get("source") or "").strip().lower() == "transitous"
            for opt in payload.get("options") or []
            for leg in opt.get("legs") or []
        )
        assert page.locator("#tripResults .tp-attribution").count() == (1 if has_transitous else 0)
    finally:
        context.close()

    assert replay_server["flights"].replayed_calls > 0, "the search did not use the recorded flight calls"
    assert not no_outbound_network, f"the server tried to reach the network: {no_outbound_network}"
    # Every external request was answered by a stub or aborted, never fetched
    assert all(not u.startswith(base_url) for u in external_requests)


# A trip-search answer with one Transitous train leg, for the attribution line. The operator name carries
# markup to check that leg text is escaped, never written into the page as HTML.
_TRANSITOUS_TRIP_PAYLOAD = {
    "options": [{
        "kind": "side",
        "depart_at": "2026-11-12T08:00",
        "arrive_at": "2026-11-12T14:30",
        "total_try": 4200,
        "true_total_try": 4200,
        "rank_total_try": 4200,
        "price_complete": True,
        "duration_mins": 390,
        "badges": [],
        "stops": ["VIE"],
        "risk": {"level": "low", "reasons": []},
        "legs": [
            {"type": "flight", "operator": "LOT", "from": "ATH", "to": "VIE",
             "depart_at": "2026-11-12T08:00", "arrive_at": "2026-11-12T10:00", "price_try": 3000},
            {"type": "train", "operator": "<img src=x id=injected>OBB", "from": "Wien", "to": "Praha",
             "depart_at": "2026-11-12T10:30", "arrive_at": "2026-11-12T14:30", "price_try": 1200,
             "source": "transitous"},
        ],
    }],
    "warnings": [],
    "searched_dates": [SEARCH_DATE],
}


def test_trip_results_show_transitous_attribution(chromium, replay_server, no_outbound_network):
    """The real page renders a canned /api/trip-search answer that has a Transitous leg: the attribution
    line links to transitous.org/sources in a new tab, and the leg's text is escaped."""
    import json

    base_url = replay_server["url"]
    page_errors = []
    context = chromium.new_context(locale="tr-TR", timezone_id="Europe/Istanbul")
    try:
        def handle_route(route):
            url = route.request.url
            if url.startswith(base_url + "/api/trip-search"):
                route.fulfill(status=200, content_type="application/json",
                              body=json.dumps(_TRANSITOUS_TRIP_PAYLOAD))
            elif url.startswith(base_url + "/"):
                route.continue_()
            else:
                content_type = _EXTERNAL_STUBS.get(route.request.resource_type)
                if content_type:
                    route.fulfill(status=200, content_type=content_type, body="/* stubbed by test_browser_smoke */")
                else:
                    route.abort()

        context.route("**/*", handle_route)
        page = context.new_page()
        page.set_default_timeout(PAGE_TIMEOUT_MS)
        page.on("pageerror", lambda exc: page_errors.append(str(exc)))
        page.goto(base_url + "/", wait_until="load")

        page.fill("#tpOrigin", SEARCH_ORIGIN)
        page.fill("#tpDestination", SEARCH_DESTINATION)
        page.fill("#tpDateStart", SEARCH_DATE)
        page.click("#btnTripSearch")
        page.wait_for_selector("#tripResults .tp-card, #tripResults .tp-error")
        assert page.locator("#tripResults .tp-error").count() == 0
        assert not page_errors, f"uncaught exceptions after the search: {page_errors}"

        attribution = page.locator("#tripResults .tp-attribution")
        assert attribution.count() == 1
        assert attribution.is_visible()
        assert "Toplu taşıma verisi" in attribution.inner_text()
        link = attribution.locator("a")
        assert link.get_attribute("href") == "https://transitous.org/sources"
        assert link.get_attribute("target") == "_blank"
        assert link.get_attribute("rel") == "noopener noreferrer"
        assert page.locator("#injected").count() == 0, "a leg's operator name was written into the page as HTML"
    finally:
        context.close()
    assert not no_outbound_network, f"the server tried to reach the network: {no_outbound_network}"
