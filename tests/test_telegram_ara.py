"""Telegram /ara end to end on the route engine: real RouteEngine and TripPlanner, fake providers, no network.

Milano -> Barcelona: Iberia direct 9000; side route Ryanair BGY -> GRO 1200 + RegioJet Girona -> Barcelona 300
(transfers free with FakeCosts, so the side route costs 1500).
"""

import unittest
from unittest import mock

from tests.test_route_engine import flight, make_engine, seg
from travel_engine.telegram_bot import TelegramCommandBot
from travel_engine.trip_planner import TripPlanner

OWNER = "111"
DAY = "2030-10-28"
DIRECT = {("Milano", "Barcelona", DAY): [flight("Iberia", "08:00 – 10:10", 9000, "MXP ➔ BCN")]}
SIDE = {("BGY", "GRO", DAY): [flight("Ryanair", "07:00 – 08:20", 1200, "BGY ➔ GRO")]}
SEGMENTS = {("Girona", "Barcelona"): [seg("Girona", "Barcelona-Sants", "10:00", 60, 300)]}
ERROR_REPLY = "⚠️ Komut işlenirken bir hata oluştu. Lütfen tekrar deneyin."


class _Notifier:
    def __init__(self):
        self.config = {"telegram_bot_token": "token", "telegram_chat_id": OWNER, "notifications_enabled": True}
        self.sent = []

    def _post_telegram(self, text, disable_preview=True):
        self.sent.append(text)
        return True, ""


def _update(text):
    return {"update_id": 1, "message": {"message_id": 5, "chat": {"id": int(OWNER)}, "text": text}}


class AraOnRouteEngineTests(unittest.TestCase):
    def make_bot(self, table, segments=SEGMENTS):
        self.engine, self.flights, self.ground, _ = make_engine(table, segments)
        self.notifier = _Notifier()
        planner = TripPlanner(self.flights, route_engine=self.engine)
        # The bot's own flight provider must not be used by /ara any more
        self.unused_provider = mock.Mock()
        return TelegramCommandBot(self.notifier, self.unused_provider, trip_planner=planner)

    def ara(self, bot):
        bot.handle_update(_update(f"/ara Milano Barcelona {DAY}"))
        return self.notifier.sent[-1]

    def test_direct_and_side_route_sections_come_from_the_route_engine(self):
        bot = self.make_bot({**DIRECT, **SIDE})
        reply = self.ara(bot)

        self.assertEqual(len(self.notifier.sent), 2)
        self.assertIn("🔎 Aranıyor: Milano ➔ Barcelona (28.10.2030)", self.notifier.sent[0])
        self.assertIn("🔎 <b>Milano ➔ Barcelona</b> · 28.10.2030", reply)
        self.assertIn("✈️ <b>En ucuz direkt:</b> Iberia · 08:00–10:10 ·", reply)
        self.assertIn("⏱ 2 sa 10 dk", reply)
        self.assertIn("<b>9,000 ₺</b>", reply)
        self.assertIn('🔗 <a href="https://www.google.com/travel/flights?q=test">Google Flights</a>', reply)
        self.assertIn("🚆 <b>Yan rota önerileri</b>", reply)
        self.assertIn("✈️ Ryanair BGY→GRO 07:00–08:20", reply)
        self.assertIn("Girona", reply)
        self.assertIn("1,500 ₺", reply)
        self.assertIn("<code>+7,500 ₺</code> tasarruf", reply)
        self.assertIn("Her segment ayrı bilet olarak alınır", reply)
        # The engine made the side-route search itself; the bot's provider was never called
        self.assertIn(("BGY", "GRO", DAY), self.flights.calls)
        self.assertTrue(any(call[:2] == ("Girona", "Barcelona") for call in self.ground.calls))
        self.unused_provider.search_flights.assert_not_called()
        self.assertFalse(bot.is_busy)

    def test_without_a_direct_flight_the_side_routes_are_still_shown(self):
        bot = self.make_bot(dict(SIDE))
        reply = self.ara(bot)
        self.assertIn("✈️ Direkt uçuş bulunamadı.", reply)
        self.assertIn("🚆 <b>Yan rota önerileri</b>", reply)
        self.assertIn("Ryanair", reply)
        self.assertNotIn("tasarruf", reply)

    def test_without_a_side_route_the_direct_flight_is_still_shown(self):
        bot = self.make_bot(dict(DIRECT), segments={})
        reply = self.ara(bot)
        self.assertIn("En ucuz direkt:</b> Iberia", reply)
        self.assertIn("🚆 Yan rota bulunamadı.", reply)

    def test_nothing_found(self):
        bot = self.make_bot({}, segments={})
        reply = self.ara(bot)
        self.assertIn("✈️ Direkt uçuş bulunamadı.", reply)
        self.assertIn("🚆 Yan rota bulunamadı.", reply)

    def test_engine_warnings_are_shown_when_nothing_is_found(self):
        warnings = [
            "Uçuş araması başarısız: zaman aşımı",
            "'Atlantis' için havalimanı bulunamadı",
            "Google uçuş aramalarını geçici olarak engelledi; biraz sonra tekrar deneyin.",
            "dördüncü uyarı gösterilmez",
        ]
        bot = self.make_bot({}, segments={})
        result = {"options": [], "warnings": warnings, "budget_exhausted": True}
        with mock.patch.object(bot.trip_planner, "plan_trip", return_value=result):
            reply = self.ara(bot)
        self.assertIn("✈️ Direkt uçuş bulunamadı.", reply)
        self.assertIn("🚆 Yan rota bulunamadı.", reply)
        self.assertIn("⚠️ Uçuş araması başarısız: zaman aşımı", reply)
        self.assertIn("⚠️ &#x27;Atlantis&#x27; için havalimanı bulunamadı", reply)
        self.assertIn("⚠️ Google uçuş aramalarını geçici olarak engelledi", reply)
        self.assertNotIn("dördüncü uyarı", reply)   # at most the first three
        self.assertIn("Arama bütçesi doldu", reply)

    def test_without_warnings_the_reply_is_unchanged(self):
        expected = "\n".join([
            "🔎 <b>Milano ➔ Barcelona</b> · 28.10.2030",
            "",
            "✈️ Direkt uçuş bulunamadı.",
            "",
            "🚆 Yan rota bulunamadı.",
            "",
            "ℹ️ <i>Her segment ayrı bilet olarak alınır. Bir aksama olursa bağlantı "
            "kaçabilir; aktarma sürelerini kendiniz kontrol edin.</i>",
        ])
        for result in ({"options": []}, {"options": [], "warnings": [], "budget_exhausted": False}):
            bot = self.make_bot({}, segments={})
            with mock.patch.object(bot.trip_planner, "plan_trip", return_value=result):
                self.assertEqual(self.ara(bot), expected)

    def test_search_error_sends_the_usual_error_message_and_frees_the_lock(self):
        bot = self.make_bot({**DIRECT, **SIDE})
        with mock.patch.object(self.engine, "search", side_effect=RuntimeError("engine down")):
            reply = self.ara(bot)
        self.assertEqual(reply, ERROR_REPLY)
        self.assertFalse(bot.is_busy)
        # The next search works again
        self.assertIn("Iberia", self.ara(bot))

    def test_busy_lock_rejects_a_second_search_without_searching(self):
        bot = self.make_bot({**DIRECT, **SIDE})
        self.assertTrue(bot._search_lock.acquire(blocking=False))
        try:
            bot.handle_update(_update(f"/ara Milano Barcelona {DAY}"))
        finally:
            bot._search_lock.release()
        self.assertEqual(self.notifier.sent, ["Önceki arama sürüyor, lütfen bekleyin."])
        self.assertEqual(self.flights.calls, [])

    def test_side_route_is_shown_even_when_many_direct_flights_rank_above_it(self):
        # 12 direct flights at 5000-5110 score better than the slow 3000 side route (1200 flight + 1800
        # overnight train), so the planner's options list (first 10 by score) holds only direct flights.
        directs = [flight("Iberia", f"{8 + i:02d}:00 – {10 + i:02d}:10", 5000 + 10 * i, "MXP ➔ BCN")
                   for i in range(12)]
        segments = {("Girona", "Barcelona"): [seg("Girona", "Barcelona-Sants", "10:00", 900, 1800)]}
        bot = self.make_bot({("Milano", "Barcelona", DAY): directs, **SIDE}, segments=segments)
        reply = self.ara(bot)
        self.assertNotIn("Yan rota bulunamadı", reply)
        self.assertIn("🚆 <b>Yan rota önerileri</b>", reply)
        self.assertIn("✈️ Ryanair BGY→GRO 07:00–08:20", reply)
        self.assertIn("3,000 ₺", reply)
        self.assertIn("<code>+2,000 ₺</code> tasarruf", reply)
        self.assertNotIn("rota daha", reply)   # one side route, shown

    def test_connection_without_a_readable_layover_code_is_marked(self):
        # A Google card that says "1 aktarma" but names no layover airport: the engine leaves layovers
        # empty, the leg keeps the card's stops text.
        connecting = flight("Iberia", "08:00 – 12:10", 9000, "MXP ➔ BCN", direct=False, layover="")
        bot = self.make_bot({("Milano", "Barcelona", DAY): [connecting]}, segments={})
        reply = self.ara(bot)
        self.assertIn("✈️ <b>En ucuz direkt:</b> Iberia (aktarmalı) ·", reply)

    def test_non_stop_flight_is_not_marked(self):
        bot = self.make_bot(dict(DIRECT), segments={})
        reply = self.ara(bot)
        self.assertIn("✈️ <b>En ucuz direkt:</b> Iberia · 08:00–10:10 ·", reply)
        self.assertNotIn("aktarmalı", reply)

    def test_takip_after_ara_keeps_the_remembered_query(self):
        bot = self.make_bot({**DIRECT, **SIDE})
        bot.tracker = mock.Mock()
        self.ara(bot)
        self.assertEqual(bot._last_query(OWNER)["depart_dates"], [DAY])
        self.assertEqual((bot._last_query(OWNER)["origin"], bot._last_query(OWNER)["destination"]),
                         ("Milano", "Barcelona"))


if __name__ == "__main__":
    unittest.main()


class BudgetNoticeTests(unittest.TestCase):
    def test_budget_message_appears_once_and_failures_keep_their_place(self):
        from travel_engine.route_engine.constants import BUDGET_NOTE_PREFIX, BUDGET_WARNING
        from travel_engine.telegram_bot import format_results
        result = {
            "options": [],
            "budget_exhausted": True,
            "warnings": [BUDGET_WARNING, BUDGET_NOTE_PREFIX + "aktarma merkezleri (2026-12-05)",
                         "Uçuş araması başarısız: IST ➔ BER (2026-12-05)",
                         "2 uçuş okunamadı (havalimanı ya da saat bilgisi eksik): IST ➔ BER",
                         "Google uçuş aramalarını geçici olarak engelledi."],
        }
        text = format_results("Istanbul", "Berlin", "2026-12-05", result)
        self.assertEqual(text.count("Arama bütçesi doldu"), 1, text)
        self.assertIn("Uçuş araması başarısız", text)
        self.assertIn("engelledi", text)
        self.assertNotIn("tam taranamayan", text)
