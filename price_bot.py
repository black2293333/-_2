import asyncio, html, json, os, re
from urllib.parse import quote_plus

from aiogram import Bot, Dispatcher, F, types
from aiogram.filters import Command, CommandObject
from playwright.async_api import async_playwright

BOT_TOKEN = "ВСТАВЬ_ТОКЕН_НОВОГО_БОТА"
OWNER_ID = 1995213923
CHECK_EVERY = 3 * 60 * 60  # проверка отслеживаемых товаров, секунды
WATCH_FILE = "watch.json"

# название: (адрес поиска, как выглядит ссылка на товар)
SHOPS = {
    "DNS": ("https://www.dns-shop.ru/search/?q={}", r"/product/"),
    "Ситилинк": ("https://www.citilink.ru/search/?text={}", r"/product/"),
    "Онлайнтрейд": ("https://www.onlinetrade.ru/sitesearch.html?query={}", r"/catalogue/.+-\d+\.html"),
    "XCOM-SHOP": ("https://www.xcom-shop.ru/search/?text={}", r"xcom-shop\.ru/.+_\d+\.html"),
    "Ozon": ("https://www.ozon.ru/search/?text={}", r"/product/"),
    "WB": ("https://www.wildberries.ru/catalog/0/search.aspx?search={}", r"/catalog/\d+/detail"),
}

# Собирает карточки: ссылка на товар + ближайший блок вокруг неё, где есть цена
JS = r"""(pattern) => {
  const re = new RegExp(pattern), groups = new Map();
  const key = a => a.href.split(/[?#]/)[0];
  const links = [...document.querySelectorAll('a[href]')].filter(a => re.test(key(a)));
  for (const a of links) {
    if (!groups.has(key(a))) groups.set(key(a), []);
    groups.get(key(a)).push(a);
  }
  return [...groups].map(([url, as]) => {
    const title = as.flatMap(a => [a.getAttribute('aria-label') || '', a.innerText || ''])
                    .sort((x, y) => y.length - x.length)[0];
    let el = as[0];
    while (el.parentElement) {
      if (el.innerText.includes('₽')) break;
      const p = el.parentElement;
      if ([...p.querySelectorAll('a[href]')].some(a => re.test(key(a)) && key(a) !== url)) break;
      el = p;
    }
    return {url, title, text: el.innerText};
  });
}"""

bot = Bot(BOT_TOKEN)
dp = Dispatcher()
lock = asyncio.Lock()
context = None


def get_price(text):
    # выкидываем рассрочку, бонусы и размер скидки
    lines = [l for l in text.split("\n") if not re.search(r"мес|бонус|выгода|×|^\s*[-−+]", l, re.I)]
    found = re.findall(r"(\d[\d\s]*)₽", "\n".join(lines))
    prices = [int(re.sub(r"\s", "", p)) for p in found]
    return min((p for p in prices if p > 50), default=None)


async def search_shop(name, query):
    url, pattern = SHOPS[name]
    page = await context.new_page()
    try:
        await page.goto(url.format(quote_plus(query)), timeout=45000, wait_until="domcontentloaded")
        await page.wait_for_timeout(7000)
        await page.mouse.wheel(0, 2000)
        await page.wait_for_timeout(2000)
        cards = await page.evaluate(JS, pattern)
        words = query.lower().split()
        items = []
        for c in cards:
            title = " ".join(c["title"].split())
            price = get_price(c["text"])
            if price and all(w in title.lower() for w in words):
                items.append((price, name, title[:90], c["url"]))
        return sorted(items)[:3], None if items else "не нашёл (капча, защита или нет товара)"
    except Exception as e:
        return [], f"ошибка {type(e).__name__}"
    finally:
        await page.close()


async def search_all(query):
    items, problems = [], []
    async with lock:
        for name in SHOPS:  # по очереди, чтобы не злить защиту
            found, error = await search_shop(name, query)
            items += found
            if error:
                problems.append(f"{name}: {error}")
    return sorted(items), problems


def format_result(query, items, problems):
    text = f"🔎 <b>{html.escape(query)}</b>\n\n"
    for price, shop, title, url in items[:8]:
        text += f'<b>{price} ₽</b> | {shop}\n<a href="{html.escape(url)}">{html.escape(title)}</a>\n\n'
    if problems:
        text += "⚠️ " + "\n".join(problems)
    return text


def load_watch():
    if not os.path.exists(WATCH_FILE):
        return {}
    with open(WATCH_FILE, encoding="utf-8") as f:
        return json.load(f)


def save_watch(data):
    with open(WATCH_FILE, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False)


@dp.message(F.from_user.id == OWNER_ID, Command("start"))
async def start(m: types.Message):
    await m.answer("Напиши название товара.\n/watch товар — следить за ценой\n"
                   "/list — список\n/del товар — убрать")


@dp.message(F.from_user.id == OWNER_ID, Command("watch"))
async def watch(m: types.Message, command: CommandObject):
    if not command.args:
        return await m.answer("Пример: /watch rtx 5060")
    await m.answer("Ищу, это займёт пару минут...")
    items, problems = await search_all(command.args)
    data = load_watch()
    data[command.args] = items[0][0] if items else None
    save_watch(data)
    await m.answer(format_result(command.args, items, problems), parse_mode="HTML")


@dp.message(F.from_user.id == OWNER_ID, Command("list"))
async def show_list(m: types.Message):
    rows = [f"{q}: {p or '—'} ₽" for q, p in load_watch().items()]
    await m.answer("\n".join(rows) or "Список пуст")


@dp.message(F.from_user.id == OWNER_ID, Command("del"))
async def delete(m: types.Message, command: CommandObject):
    data = load_watch()
    removed = command.args in data
    data.pop(command.args, None)
    save_watch(data)
    await m.answer("Убрал" if removed else "Такого нет, смотри /list")


@dp.message(F.from_user.id == OWNER_ID, F.text)
async def search(m: types.Message):
    await m.answer("Ищу, это займёт пару минут...")
    items, problems = await search_all(m.text)
    await m.answer(format_result(m.text, items, problems), parse_mode="HTML")


async def monitor():
    while True:
        await asyncio.sleep(CHECK_EVERY)
        for query in list(load_watch()):
            try:
                items, _ = await search_all(query)
                data = load_watch()
                if query not in data or not items:
                    continue
                old, new = data[query], items[0][0]
                data[query] = new
                save_watch(data)
                if old and new < old:
                    await bot.send_message(OWNER_ID, f"📉 Было {old} ₽, стало {new} ₽\n"
                                           + format_result(query, items, []), parse_mode="HTML")
            except Exception as e:
                print("Ошибка проверки:", e)


async def main():
    global context
    async with async_playwright() as p:
        # окно видимое, чтобы можно было пройти капчу руками; профиль сохраняется
        context = await p.chromium.launch_persistent_context("browser_profile", headless=False, locale="ru-RU")
        task = asyncio.create_task(monitor())
        try:
            await dp.start_polling(bot)
        finally:
            task.cancel()
            await context.close()


if __name__ == "__main__":
    asyncio.run(main())
