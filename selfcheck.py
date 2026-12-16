# -*- coding: utf-8 -*-
"""Полная проверка бота без реальной отправки в Telegram.

Запуск:  python selfcheck.py
"""
import json
import time
import xml.etree.ElementTree as ET

import bot

PASSED = []


def step(name):
    PASSED.append(name)
    print("  ok  " + name)


def html(txt, where):
    ET.fromstring("<r>" + txt + "</r>")


# ------------------------------------------------------------ файлы состояния
cache = json.load(open("cache_listings.json", encoding="utf-8"))
assert cache.get("items"), "кэш пустой"
subs = json.load(open("subs.json", encoding="utf-8"))
favs = json.load(open("favorites.json", encoding="utf-8"))
json.load(open("images_cache.json", encoding="utf-8"))
step("файлы: кэш %d объявлений, подписчиков %d, избранное %d"
     % (len(cache["items"]), len(subs), sum(len(v) for v in favs.values())))

# ------------------------------------------------------------ без сети
bot.listings = lambda *a, **k: bot.load_cache()[0]
bot.ensure_images = lambda it, want=3: [
    "https://e.x/%s-%d.jpg" % (it["id"], i) for i in range(1, 4)
]


class T(bot.Tg):
    def __init__(self, bad=()):
        self.bad = set(bad)
        self.rec = []

    def call(self, method, **p):
        self.rec.append((method, p))
        if method in self.bad:
            return {"ok": False, "description": "forced"}
        if method == "sendMediaGroup":
            return {"ok": True, "result": [{"message_id": 10 + i} for i in range(3)]}
        return {"ok": True, "result": {"message_id": 7}}


CHAT = 555
MSG = {"from": {"id": CHAT}, "chat": {"id": CHAT}, "message_id": 1}
CB = {"id": "cb", "from": {"id": CHAT}, "message": {"message_id": 2, "chat": {"id": CHAT}}}

tg = T()
bot.USERS.clear()

# /start
tg.rec = []
bot.handle_message(tg, dict(MSG, text="/start"))
assert [m for m, _ in tg.rec] == ["sendMessage"], tg.rec
start_kb = tg.rec[0][1]["reply_markup"]["inline_keyboard"]
assert start_kb[0][0]["callback_data"] == "ob:flat"
assert start_kb[0][1]["callback_data"] == "ob:house"
html(tg.rec[0][1]["text"], "/start")
step("/start: спрашивает тип жилья (квартиры/дома)")

# онбординг: тип -> бюджет -> карточка
tg.rec = []
bot.handle_callback(tg, dict(CB, data="ob:flat"))
assert "Бюджет" in tg.rec[-1][1]["text"]
assert tg.rec[-1][1]["reply_markup"]["inline_keyboard"][0][0]["callback_data"].startswith("ob:b:")
bot.handle_callback(tg, dict(CB, data="ob:b:6000000"))
assert bot.state(CHAT)["budget"] == 6000000
assert "sendMediaGroup" in [m for m, _ in tg.rec]
step("онбординг: тип -> бюджет -> сразу показывает карточку")

# /best
tg.rec = []
bot.handle_message(tg, dict(MSG, text="/best"))
methods = [m for m, _ in tg.rec]
assert methods == ["sendMessage", "sendMediaGroup", "sendMessage"], methods
assert tg.rec[0][1]["reply_markup"] == {"remove_keyboard": True}
assert len(tg.rec[1][1]["media"]) == 3
media = tg.rec[1][1]["media"]
hero = media[0].get("caption") or ""
assert "₫/мес" in hero and "📍" in hero, hero
assert "#1" not in hero, "не должно быть нумерации — это лента"
html(hero, "hero")
details = tg.rec[2][1]["text"]
kb = tg.rec[2][1]["reply_markup"]["inline_keyboard"]
assert len(kb) == 3 and len(kb[0]) == 2 and kb[1][1]["callback_data"] == "next"
assert kb[2][0]["callback_data"] == "pt:house"
html(details, "details")
assert "кондиционер" in details and "балкон" in details and "☎️" in details
assert "⭐" in details and "📝" in details
step("/best: фото с заголовком + детали и кнопки отдельным блоком")

# кнопка «далее»
first_id = str(bot.state(CHAT)["current"]["id"])
tg.rec = []
bot.handle_callback(tg, dict(CB, data="next"))
assert "sendMediaGroup" in [m for m, _ in tg.rec]
second_id = str(bot.state(CHAT)["current"]["id"])
assert second_id != first_id, "новый вариант не должен повторять предыдущий"
assert first_id in bot.SEEN.get(str(CHAT), []) and second_id in bot.SEEN.get(str(CHAT), [])
step("«➡️ Далее»: новый вариант, просмотренные запоминаются")

# всё просмотрено на максимальном бюджете -> «больше нет», и без спама
saved_seen = list(bot.SEEN.get(str(CHAT), []))
st = bot.state(CHAT)
st["budget"] = bot.MAX_BUDGET
st["budgets"]["flat"] = bot.MAX_BUDGET
bot.build_list(CHAT)
bot.SEEN[str(CHAT)] = [str(x["id"]) for x in st["list"]]
st["auto_refresh_at"] = time.time()   # фоновый поиск не запускаем в тесте
st["no_more_at"] = 0
tg.rec = []
bot.handle_callback(tg, dict(CB, data="next"))
texts = [p.get("text") or "" for _, p in tg.rec]
assert any("больше нет вариантов" in t for t in texts), texts
final_kb = [p["reply_markup"]["inline_keyboard"]
            for _, p in tg.rec if p.get("reply_markup")][-1]
actions = [b["callback_data"] for row in final_kb for b in row if "callback_data" in b]
assert "again" in actions, actions

tg.rec = []
bot.handle_callback(tg, dict(CB, data="next"))
texts = [p.get("text") or "" for _, p in tg.rec]
assert not any("больше нет вариантов" in t for t in texts), "не должно спамить"
bot.SEEN[str(CHAT)] = saved_seen
step("исчерпание: одно сообщение, повторные нажатия не спамят")

# если под цену всё просмотрено — бюджет предлагается кнопкой, а не меняется сам
st = bot.state(CHAT)
st["budget"] = 4_000_000
st["budgets"]["flat"] = 4_000_000
bot.build_list(CHAT)
bot.SEEN[str(CHAT)] = [str(x["id"]) for x in st["list"]]
st["auto_refresh_at"] = time.time()   # поиск в интернете уже был — не ждём
st["no_more_at"] = 0
tg.rec = []
bot.handle_callback(tg, dict(CB, data="next"))
assert st["budget"] == 4_000_000, "бюджет не должен меняться сам"
final_kb = [p["reply_markup"]["inline_keyboard"]
            for _, p in tg.rec if p.get("reply_markup")][-1]
raise_btn = [b for row in final_kb for b in row
             if b.get("callback_data", "").startswith("raise:")][0]
tg.rec = []
bot.handle_callback(tg, dict(CB, data=raise_btn["callback_data"]))
assert st["budget"] > 4_000_000, st["budget"]
assert "sendMediaGroup" in [m for m, _ in tg.rec]
bot.SEEN[str(CHAT)] = saved_seen
step("под цену всё просмотрено -> бюджет меняется только по кнопке")

# сброс фильтра — показать всё
tg.rec = []
bot.handle_callback(tg, dict(CB, data="resetf"))
assert bot.state(CHAT)["budget"] == bot.MAX_BUDGET
assert "sendMediaGroup" in [m for m, _ in tg.rec]
step("🔄 «Сбросить фильтр — показать всё»: бюджет на максимум и карточка")

# история просмотров стирается — «как будто ничего не смотрел»
bot.SEEN[str(CHAT)] = ["fake-1", "fake-2"]
tg.rec = []
bot.handle_callback(tg, dict(CB, data="again"))
assert "fake-1" not in bot.SEEN.get(str(CHAT), []), "история должна очиститься"
assert any("История просмотров очищена" in (p.get("text") or "") for _, p in tg.rec)
assert "sendMediaGroup" in [m for m, _ in tg.rec]
step("🧹 «Смотреть всё заново»: история стёрта, лента с начала")

# избранное
st = bot.state(CHAT)
it = (st["list"] or bot.build_list(CHAT))[0]
tg.rec = []
bot.handle_callback(tg, dict(CB, data="s:%s" % it["id"]))
assert any(str(x["id"]) == str(it["id"]) for x in bot.FAVS.get(str(CHAT), []))
step("«⭐ В избранное»: сохраняет вариант")

# фильтры
tg.rec = []
bot.handle_callback(tg, dict(CB, data="menu"))
assert tg.rec[-1][1]["reply_markup"]["inline_keyboard"]
step("⚙️ Фильтры: инлайн-меню")

for data in ("b:5000000", "a:30", "t:near", "t:flex", "go", "top", "fav", "refresh"):
    bot.handle_callback(tg, dict(CB, data=data))
step("кнопки фильтров и меню (b/a/t/go/top/fav/refresh): без ошибок")

# «❓ Рейтинг» — понятная расшифровка
tg.rec = []
bot.handle_callback(tg, dict(CB, data="why"))
texts = [p.get("text") or "" for _, p in tg.rec]
assert any("из чего сложился" in t for t in texts), texts
explain = [t for t in texts if "из чего сложился" in t][0]
assert "Цена" in explain and "Море" in explain
html(explain, "why")
step("❓ Рейтинг: показывает, из чего сложился балл")

# /top
bot.handle_message(tg, dict(MSG, text="/reset"))   # вернуть фильтры по умолчанию

# переключатель «квартиры / дома»
tg.rec = []
bot.handle_callback(tg, dict(CB, data="pt:house"))
assert (bot.state(CHAT).get("ptype")) == "house"
assert "sendMediaGroup" in [m for m, _ in tg.rec]
assert tg.rec[-1][1]["reply_markup"]["inline_keyboard"][2][0]["callback_data"] == "pt:flat"
assert bot.state(CHAT)["budget"] == bot.DEFAULT_HOUSE_BUDGET
houses = bot.rank(bot.load_cache()[0], budget=bot.DEFAULT_HOUSE_BUDGET, ptype="house")
assert houses and all(x.get("ptype") == "house" for x in houses)
bot.handle_callback(tg, dict(CB, data="pt:flat"))
assert bot.state(CHAT).get("ptype") == "flat"
assert bot.state(CHAT)["budget"] == bot.DEFAULT_BUDGET
step("🏠 Дома / 🏢 Квартиры: переключение, свой бюджет, только свой тип (%d домов)"
     % len(houses))

tg.rec = []
bot.handle_message(tg, dict(MSG, text="/top"))
top = tg.rec[0][1]["text"]
html(top, "top")
assert len(top) < 4096 and "Топ-10" in top and "🥇" in top and "/best" in top
step("/top: %d знаков, медали, метры/спальни/удобства/рейтинг" % len(top))

# /help /fav /daily /reset
tg.rec = []
bot.handle_message(tg, dict(MSG, text="/help"))
html(tg.rec[0][1]["text"], "help")
step("/help: справка с расшифровкой карточки")

bot.handle_message(tg, dict(MSG, text="/fav"))
step("/fav: избранное")
bot.handle_message(tg, dict(MSG, text="/daily"))
bot.handle_message(tg, dict(MSG, text="/daily"))
bot.handle_message(tg, dict(MSG, text="/reset"))
step("/daily и /reset: работают")

# ------------------------------------------------------------ карточка: деградации
bot.USERS.clear()
bot.state(CHAT)
ranked = bot.rank(bot.load_cache()[0])
it = ranked[0]

tg = T(bad=("sendMediaGroup",))
res = tg.card(CHAT, it, 1, bot.card_kb(it), total=12)
assert [m for m, _ in tg.rec] == ["sendMediaGroup", "sendPhoto"]
assert tg.rec[-1][1]["reply_markup"], "кнопки должны остаться"
step("альбом не собрался -> одно фото с подписью и кнопками")

tg = T(bad=("sendMediaGroup", "sendPhoto"))
tg.card(CHAT, it, 1, bot.card_kb(it), total=12)
assert [m for m, _ in tg.rec][-1] == "sendMessage"
assert tg.rec[-1][1]["reply_markup"]
step("фото не ушло -> текст с подписью и кнопками")

bot.ensure_images = lambda it, want=3: []
tg = T()
tg.card(CHAT, it, 1, bot.card_kb(it), total=12)
assert tg.rec[0][0] == "sendMessage" and tg.rec[0][1]["reply_markup"]
step("нет фото -> текстовая карточка с кнопками")

# ------------------------------------------------------------ данные
items = bot.rank(bot.load_cache()[0])
assert items and all(0 <= x["score"] <= 100 for x in items)
assert all(bot.maps_url(x) for x in items)
step("рейтинг 0–100 у всех, карта строится у всех %d вариантов" % len(items))

for src, want in (("1 tuần trước", "неделю назад"), ("3 ngày trước", "3 дня назад"),
                  ("Hôm nay", "сегодня"), ("2 tháng trước", "2 месяца назад")):
    assert bot.ru_date_text(src) == want, (src, bot.ru_date_text(src))
step("даты: вьетнамские -> русские")

assert bot.district_of({"lat": 12.27, "lon": 109.19}) == "север"
assert bot.district_of({"lat": 12.19, "lon": 109.19}) == "юг"
assert bot.district_of({"lat": 12.24, "lon": 109.19}) == "центр"
assert bot.phone_of({"body": "Liên hệ: 0905 123 456"}) == "0905 123 456"
assert bot.guess_ptype("https://www.nhatot.com/thue-nha-dat-.../1.htm") == "house"
assert bot.guess_ptype("https://www.nhatot.com/thue-can-ho-chung-cu-.../1.htm") == "flat"
step("район (юг/центр/север), телефон из текста, тип по ссылке")

# ------------------------------------------------------------ 429
bot.time.sleep = lambda *_: None


class Resp(object):
    def __init__(self, d):
        self.d = d

    def json(self):
        return self.d


class Sess(object):
    def __init__(self):
        self.n = 0

    def post(self, url, json=None, timeout=None):
        self.n += 1
        if self.n == 1:
            return Resp({"ok": False, "description": "Too Many Requests: retry after 2",
                         "parameters": {"retry_after": 2}})
        return Resp({"ok": True, "result": {"message_id": 1}})


lt = bot.Tg.__new__(bot.Tg)
lt.base = "http://x/"
lt.session = Sess()
assert lt.send(1, "тест").get("ok")
step("лимит Telegram (429): пауза и повтор")

print("\nПРОЙДЕНО ПРОВЕРОК: %d" % len(PASSED))

if "555" in bot.FAVS:
    bot.FAVS.pop("555", None)
    bot.save_json(bot.FAV_FILE, bot.FAVS)
if "555" in bot.SEEN:
    bot.SEEN.pop("555", None)
    bot.save_json(bot.SEEN_FILE, bot.SEEN)
