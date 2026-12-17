import asyncio, aiohttp, asyncpg, hashlib, logging, os, pytz, re, json
import cyrtranslit
import httpx
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo
from bs4 import BeautifulSoup
from groq import Groq


DB_URL = os.getenv("DATABASE_URL")
GROQ_API_KEY = os.getenv("GROQ_API_KEY")
TZ = ZoneInfo("Europe/Belgrade")

# Initialize Groq client. Direct (trust_env=False) requests to api.groq.com now
# get HTTP 403 from Groq; the proxy (v.ss.ru:8888) works, so keep trust_env on.
groq_client = Groq(api_key=GROQ_API_KEY, http_client=httpx.Client(trust_env=True, timeout=30)) if GROQ_API_KEY else None

# Translation retry policy: max attempts per event, exponential backoff base/cap (seconds)
MAX_TRANSLATION_ATTEMPTS = 5
BASE_BACKOFF_SECONDS = 10
MAX_BACKOFF_SECONDS = 3600
HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36",
    "Cache-Control": "no-cache",
    "Pragma": "no-cache"
}

MUNICIPALITIES = ["Barajevo", "Čukarica", "Grocka", "Lazarevac", "Mladenovac", "Novi Beograd", "Obrenovac", "Palilula", "Rakovica", "Savski venac", "Sopot", "Stari grad", "Surčin", "Voždovac", "Vračar", "Zemun", "Zvezdara"]
MUNICIPALITIES_SR = ["Барајево", "Чукарица", "Гроцка", "Лазаревац", "Младеновац", "Нови Београд", "Обреновац", "Палилула", "Раковица", "Савски венац", "Сопот", "Стари град", "Сурчин", "Вождовац", "Врачар", "Земун", "Звездара"]

TYPO_MAP = {
    "страи град": "Stari grad",
    "стари гард": "Stari grad",
    "воздовац": "Voždovac",
    "вождовац": "Voždovac",
    "чукарица": "Čukarica",
    "звездара": "Zvezdara",
    "савски венац": "Savski venac",
    "нови београд": "Novi Beograd"
}

REDUNDANT_PHRASES = [
    r'Opširnije', r'Опширније', r'Более подробно', r'In more detail', 
    r'Pročitajte više', r'Saznajte više', r'Read more'
]

CONNECTIVITY_KEYWORDS = ["internet", "mreža", "mreži", "prekid", "smetnje", "radovi", "modernizacija", "5g", "optika"]

MONTHS_MAP = {"jan": 1, "feb": 2, "mar": 3, "apr": 4, "maj": 5, "jun": 6, "jul": 7, "avg": 8, "sep": 9, "okt": 10, "nov": 11, "dec": 12}

logging.basicConfig(level=logging.INFO, format='%(asctime)s - %(levelname)s - %(message)s')

def to_latin(text):
    if not text: return ""
    try: return cyrtranslit.to_latin(text, "sr")
    except: return text

def parse_dates(text):
    if not text: return None, None
    found = []
    p1 = re.findall(r'(\d{1,2})\s*[\./]\s*(\d{1,2})\s*[\./]\s*(\d{4})', text)
    for d, m, y in p1:
        try: found.append(datetime(int(y), int(m), int(d), tzinfo=TZ))
        except: pass
    p2 = re.findall(r'(\d{4})-(\d{2})-(\d{2})', text)
    for y, m, d in p2:
        try: found.append(datetime(int(y), int(m), int(d), tzinfo=TZ))
        except: pass
    month_regex = "|".join(MONTHS_MAP.keys())
    p3 = re.findall(r'(\d{1,2})\.\s*(' + month_regex + r')[a-z]*\s*(\d{4})', text, re.IGNORECASE)
    for d, m_name, y in p3:
        try: found.append(datetime(int(y), MONTHS_MAP[m_name.lower()[:3]], int(d), tzinfo=TZ))
        except: pass
    p4 = re.search(r'(\d{1,2})-(\d{1,2})\.(\d{1,2})\.(\d{4})', text)
    if p4:
        d1, d2, m, y = p4.groups()
        try:
            found.append(datetime(int(y), int(m), int(d1), tzinfo=TZ))
            found.append(datetime(int(y), int(m), int(d2), tzinfo=TZ))
        except: pass
    if not found: return None, None
    found.sort()
    unique_found = []
    for f in found:
        if f not in unique_found: unique_found.append(f)
    if len(unique_found) >= 2: return unique_found[0], unique_found[-1]
    if len(unique_found) == 1: return unique_found[0], None
    return None, None

def clean_text(text):
    if not text: return ""
    for phrase in REDUNDANT_PHRASES:
        text = re.sub(phrase, '', text, flags=re.IGNORECASE)
    text = re.sub(r'[ \t]+', ' ', text)
    for m in MUNICIPALITIES_SR + ["ВРАЧАР", "ВОЖДОВАЦ", "ЗВЕЗДАРА", "ЗЕМУН", "НОВИ БЕОГРАД", "ПАЛИЛУЛА", "РАКОВИЦА", "САВСКИ ВЕНАЦ", "СТАРИ ГРАД"]:
        text = re.sub(f'({m})([А-ЯA-Z][а-яa-z])', r'\1 \2', text)
        text = re.sub(f'([а-яa-z])({m})', r'\1 \2', text)
    for m in MUNICIPALITIES_SR + MUNICIPALITIES + ["Воздовац", "Савски венац", "Стари град"]:
        text = re.sub(f'({m}:)', r'\n• \1', text, flags=re.IGNORECASE)
    text = re.sub(r'(\bДо \d{2}:\d{2})', r'\n📍 \1', text)
    text = re.sub(r'(\bUntil \d{2}:\d{2})', r'\n📍 \1', text)
    text = re.sub(r'([а-яa-z)])\.([А-ЯA-Z])', r'\1.\n\2', text)
    text = re.sub(r'(\d+)\s?([А-ЯA-Z][а-яa-z]{3,})', r'\1\n• \2', text)
    lines = [l.strip() for l in text.split('\n') if l.strip()]
    return '\n'.join(lines)

def detect_municipalities(text):
    if not text: return []
    t_low = text.lower()
    found = set()
    for sr, en in zip(MUNICIPALITIES_SR, MUNICIPALITIES):
        if sr.lower() in t_low or en.lower() in t_low:
            found.add(en)
    for typo, correct_en in TYPO_MAP.items():
        if typo in t_low:
            found.add(correct_en)
    return list(found)

def log_rate_limits(response):
    if response and hasattr(response, 'headers'):
        h = response.headers
        logging.info(f"Rate Limit Status: Tokens-Remaining={h.get('x-ratelimit-remaining-tokens')}, Requests-Remaining={h.get('x-ratelimit-remaining-requests')}, Reset={h.get('x-ratelimit-reset-tokens')}")

async def translate_event(title_sr, desc_sr, model="qwen/qwen3.8-27b"):
    """Translate title and description in a single Groq API call."""
    if not title_sr: title_sr = ""
    if not desc_sr: desc_sr = ""

    # Deterministic fix for electricity titles to prevent LLM hallucinations (Струја -> Электричество / врач)
    if title_sr.startswith("Струја"):
        t_ru = title_sr.replace("Струја", "Электричество")
        t_en = title_sr.replace("Струја", "Electricity")
    elif title_sr.startswith("Водовод") or title_sr.startswith("Вода"):
        t_ru = title_sr.replace("Водовод", "Водоснабжение").replace("Вода", "Вода")
        t_en = title_sr.replace("Водовод", "Water Supply").replace("Вода", "Water")
    elif title_sr.startswith("Грејање"):
        t_ru = title_sr.replace("Грејање", "Отопление")
        t_en = title_sr.replace("Грејање", "Heating")
    else:
        t_ru, t_en = None, None

    combined_text = f"TITLE: {title_sr}\n\nDESCRIPTION: {desc_sr}"

    # Protect dates from translation
    dates = re.findall(r'\d{1,2}[\./\s]+\d{1,2}[\./\s]+\d{4}', combined_text)
    for i, d in enumerate(dates):
        combined_text = combined_text.replace(d, f" [[DATE{i}]] ")

    if not groq_client:
        return t_ru or title_sr, t_en or title_sr, desc_sr, desc_sr

    try:
        system_prompt = """You are a professional translator from Serbian to Russian and English. 
Translate the provided Serbian TITLE and DESCRIPTION naturally and completely into BOTH Russian and English.

CRITICAL GRAMMAR & TRANSLATION RULES FOR RUSSIAN:
1. "Струја" means ELECTRICITY (электричество / электроэнергия). NEVER translate "Струја" as "врач", "доктор", or "physician".
2. Translate and transcribe ALL text, including proper nouns, street names, and location names, into proper Russian Cyrillic (do not leave raw Serbian spelling with characters like č, ć, ž, š, đ, lj, nj, dž, or mixed Serbian Latin/Cyrillic like Влајковићевој; transliterate or translate them naturally into Russian, e.g., Vlajkovićeva -> Влайковичева / на Влайковичевой, Surčinska -> Сурчинская / на Сурчинской).
3. When translating location references, ALWAYS use the Russian preposition "на" for streets, avenues, and squares (e.g., "на улице...", "на бульваре...", "на площади...", "на [Название улицы]"), NEVER "в".
4. Translate utility notice labels correctly: "Општина" -> "Муниципалитет", "Време" -> "Время", "Улице" -> "Улицы".
5. Preserve date placeholders like [[DATE0]] exactly as they are.
6. Return ONLY valid JSON: {"title_ru": "...", "title_en": "...", "desc_ru": "...", "desc_en": "..."}
"""

        response = groq_client.chat.completions.create(
            model=model,
            messages=[
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": combined_text[:10000]}
            ],
            temperature=0.3,
            max_tokens=8192
        )

        raw_content = response.choices[0].message.content.strip()
        match = re.search(r'\{.*\}', raw_content, re.DOTALL)
        if match:
            result = json.loads(match.group(0))
        else:
            result = json.loads(raw_content)

        if not t_ru: t_ru = result.get('title_ru') or result.get('ru') or title_sr
        if not t_en: t_en = result.get('title_en') or result.get('en') or title_sr
        d_ru = result.get('desc_ru') or result.get('description_ru') or desc_sr
        d_en = result.get('desc_en') or result.get('description_en') or desc_sr

        for i, d in enumerate(dates):
            t_ru = re.sub(rf'\[\[DATE{i}\]\]', d, t_ru, flags=re.IGNORECASE)
            t_en = re.sub(rf'\[\[DATE{i}\]\]', d, t_en, flags=re.IGNORECASE)
            d_ru = re.sub(rf'\[\[DATE{i}\]\]', d, d_ru, flags=re.IGNORECASE)
            d_en = re.sub(rf'\[\[DATE{i}\]\]', d, d_en, flags=re.IGNORECASE)

        return t_ru, t_en, d_ru, d_en

    except Exception as e:
        if hasattr(e, 'response') and e.response is not None:
            log_rate_limits(e.response)
        raise e

async def save_event(conn, event):
    try:
        raw_sr = event['description_sr']
        clean_sr = clean_text(raw_sr)
        if not clean_sr and raw_sr:
            clean_sr = raw_sr
        
        munis = event.get('municipalities') or detect_municipalities(event['title_sr'] + " " + clean_sr)
        end_t = event.get('end_time')
        if not end_t:
            if event['category'] in ['water', 'electricity', 'heating', 'ecology', 'connectivity']: end_t = event['start_time'].replace(hour=23, minute=59, second=59)
            else: end_t = event['start_time'] + timedelta(days=2)
        elif end_t.hour == 0 and end_t.minute == 0 and end_t.second == 0:
            end_t = end_t.replace(hour=23, minute=59, second=59)
        # Overnight windows (e.g. electricity 22:00-06:00) parse as end < start;
        # the end belongs to the next day.
        if end_t and end_t < event['start_time']:
            end_t = end_t + timedelta(days=1)

        row = await conn.fetchrow("SELECT id, title_sr, description_sr FROM events WHERE hash_id = $1", event['hash_id'])
        
        t_ru = event.get('title_ru')
        t_en = event.get('title_en')
        d_ru = event.get('description_ru')
        d_en = event.get('description_en')
        t_status = event.get('translation_status', 'pending')
        # Ecology events ship their own translations; do not queue them for the LLM.
        pretranslated = bool(t_ru and t_en and d_ru and d_en)

        if row:
            text_changed = row['title_sr'] != event['title_sr'] or (row['description_sr'] or "") != clean_sr
            reset = text_changed and not pretranslated
            await conn.execute("""
                UPDATE events SET
                    start_time = CASE WHEN $7 THEN $8 ELSE start_time END,
                    end_time = $1,
                    municipality = COALESCE($2, municipality),
                    title_sr = $3,
                    description_sr = $4,
                    title_sl = $5,
                    description_sl = $6,
                    title_ru = CASE WHEN $9 THEN $10 ELSE COALESCE($10, title_ru) END,
                    title_en = CASE WHEN $9 THEN $11 ELSE COALESCE($11, title_en) END,
                    description_ru = CASE WHEN $9 THEN $12 ELSE COALESCE($12, description_ru) END,
                    description_en = CASE WHEN $9 THEN $13 ELSE COALESCE($13, description_en) END,
                    translation_status = CASE WHEN $9 THEN $14 ELSE COALESCE($15, translation_status) END,
                    attempts = CASE WHEN $9 THEN 0 ELSE attempts END,
                    next_attempt_at = CASE WHEN $9 THEN now() ELSE next_attempt_at END,
                    last_error = CASE WHEN $9 THEN NULL ELSE last_error END
                WHERE hash_id = $16
            """, end_t, munis if munis else None, event['title_sr'], clean_sr, to_latin(event['title_sr']), to_latin(clean_sr),
               bool(event.get('update_start_time')), event['start_time'],
               reset, t_ru, t_en, d_ru, d_en,
               'success' if pretranslated else 'pending',
               t_status if t_status == 'success' else None, event['hash_id'])
            return

        logging.info(f"Saving new: {event['category']} - {event['title_sr'][:30]}")
        
        await conn.execute("""
            INSERT INTO events (category, title_sr, title_sl, description_sr, description_sl, region, municipality, start_time, end_time, source_url, hash_id, translation_status, title_ru, title_en, description_ru, description_en, attempts, next_attempt_at)
            VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, $13, $14, $15, $16, $17, $18)
        """, event['category'], event['title_sr'], to_latin(event['title_sr']), clean_sr, to_latin(clean_sr), 
           event.get('region'), munis if munis else None, event['start_time'], end_t, event['source_url'], event['hash_id'], t_status,
           t_ru, t_en, d_ru, d_en, 0, datetime.now(TZ))
    except Exception as e:
        logging.error(f"Save error: {type(e).__name__}: {e}")

async def scrape_electricity(session):
    events = []
    for i in range(4):
        url = f"https://elektrodistribucija.rs/planirana-iskljucenja-beograd/Dan_{i}_Iskljucenja.htm"
        try:
            async with session.get(url, headers=HEADERS, timeout=15) as resp:
                if resp.status != 200: continue
                soup = BeautifulSoup(await resp.text(), 'lxml')
                date_tag = soup.find(['b', 'B'])
                s_date, _ = parse_dates(date_tag.get_text() if date_tag else None)
                f_date = s_date or (datetime.now(TZ) + timedelta(days=i))
                target_table = None
                for t in soup.find_all(['table', 'TABLE']):
                    if len(t.find_all(['tr', 'TR'])) > 1:
                        txt = t.get_text()
                        if "Општина" in txt or "Opština" in txt: target_table = t; break
                if not target_table: continue
                for row in target_table.find_all(['tr', 'TR'])[1:]:
                    cols = row.find_all(['td', 'TD'])
                    if len(cols) >= 3:
                        m_sr, t_rng, strs = cols[0].get_text(strip=True), cols[1].get_text(strip=True), cols[2].get_text(strip=True)
                        if not m_sr or m_sr == "Општина": continue
                        start_time = f_date.replace(hour=8, minute=0)
                        h_match = re.search(r'(\d{2}):(\d{2})\s*-\s*(\d{2}):(\d{2})', t_rng)
                        end_time = start_time.replace(hour=16, minute=0)
                        if h_match:
                            h1, m1, h2, m2 = h_match.groups()
                            start_time = start_time.replace(hour=int(h1), minute=int(m1))
                            end_time = start_time.replace(hour=int(h2), minute=int(m2))
                        events.append({'category': 'electricity', 'title_sr': f"Струја ({t_rng}): {m_sr}", 'description_sr': f"Општина: {m_sr}\nВреме: {t_rng}\nУлице: {strs}", 'region': "Beograd", 'municipalities': detect_municipalities(m_sr), 'start_time': start_time, 'end_time': end_time, 'source_url': url, 'hash_id': hashlib.sha256(f"elec:{strs[:50]}:{start_time.date()}".encode()).hexdigest(), 'update_start_time': True})
        except Exception as e:
            logging.warning(f"Electricity page error {url}: {type(e).__name__}: {e}")
    return events

async def scrape_water(session):
    events = []
    
    # 1. Scrape planirani-radovi
    url_plan = "https://www.bvk.rs/planirani-radovi/"
    try:
        async with session.get(url_plan, headers=HEADERS, timeout=15) as resp:
            if resp.status == 200:
                soup = BeautifulSoup(await resp.text(), 'lxml')
                for toggle in soup.select('.toggler'):
                    t_text = toggle.get('data-title') or toggle.get_text(strip=True)
                    if not t_text: continue
                    content_div = toggle.find_next('div', class_='toggle_wrap')
                    desc = content_div.get_text(separator=' ', strip=True) if content_div else ""
                    s_date, e_date = parse_dates(t_text + " " + desc)
                    s_date = s_date or datetime.now(TZ)
                    if not e_date: e_date = s_date.replace(hour=23, minute=59)
                    clean_title = t_text
                    if re.match(r'^\d{1,2}[\./\s]+\d.[\./\s]+\d{4}\.?$', t_text): clean_title = f"Водовод: Радови {t_text}"
                    events.append({'category': 'water', 'title_sr': clean_title, 'description_sr': desc, 'region': "Beograd", 'municipalities': detect_municipalities(clean_title + " " + desc), 'start_time': s_date.replace(hour=8, minute=0), 'end_time': e_date, 'source_url': url_plan, 'hash_id': hashlib.sha256(f"water_plan:{clean_title}:{s_date.date()}".encode()).hexdigest(), 'translation_status': 'pending', 'update_start_time': True})

                content = soup.select_one('.entry-content, main, article')
                if content:
                    paragraphs = content.find_all(['p', 'h3', 'h4'])
                    current_title = None
                    current_desc = []
                    for p in paragraphs:
                        txt = p.get_text(strip=True)
                        if re.match(r'^\d{2}\.\d{2}\.\d{4}\.', txt):
                            if current_title:
                                desc = " ".join(current_desc)
                                s_date, e_date = parse_dates(current_title + " " + desc)
                                s_date = s_date or datetime.now(TZ)
                                events.append({'category': 'water', 'title_sr': current_title, 'description_sr': desc, 'region': "Beograd", 'municipalities': detect_municipalities(current_title + " " + desc), 'start_time': s_date.replace(hour=8, minute=0), 'end_time': (e_date or s_date.replace(hour=23, minute=59)), 'source_url': url_plan, 'hash_id': hashlib.sha256(f"water_plan:{current_title}".encode()).hexdigest(), 'translation_status': 'pending', 'update_start_time': True})
                            current_title = txt
                            current_desc = []
                        elif current_title:
                            current_desc.append(txt)
                    if current_title:
                        desc = " ".join(current_desc)
                        s_date, e_date = parse_dates(current_title + " " + desc)
                        s_date = s_date or datetime.now(TZ)
                        events.append({'category': 'water', 'title_sr': current_title, 'description_sr': desc, 'region': "Beograd", 'municipalities': detect_municipalities(current_title + " " + desc), 'start_time': s_date.replace(hour=8, minute=0), 'end_time': (e_date or s_date.replace(hour=23, minute=59)), 'source_url': url_plan, 'hash_id': hashlib.sha256(f"water_plan:{current_title}".encode()).hexdigest(), 'translation_status': 'pending', 'update_start_time': True})
    except Exception as e:
        logging.error(f"Error scraping planirani-radovi: {e}")

    # 2. Scrape kvarovi-na-mrezi
    url_kvarovi = "https://www.bvk.rs/kvarovi-na-mrezi/"
    try:
        async with session.get(url_kvarovi, headers=HEADERS, timeout=15) as resp:
            if resp.status == 200:
                soup = BeautifulSoup(await resp.text(), 'lxml')
                now = datetime.now(TZ)
                today_str = now.strftime('%Y-%m-%d')
                # The source lists one line per municipality+streets. Aggregate by
                # municipality so a changing street list updates one event instead
                # of creating a new one on every scrape.
                faults = {}
                for li in soup.select('div.kvr ul li, .toggle_content ul li'):
                    txt = li.get_text(separator=' ', strip=True)
                    if ':' not in txt:
                        continue
                    m_part, s_part = txt.split(':', 1)
                    m_part, s_part = m_part.strip(), s_part.strip()
                    if not m_part or not s_part:
                        continue
                    streets = faults.setdefault(m_part, [])
                    if s_part not in streets:
                        streets.append(s_part)
                for m_part, streets in faults.items():
                    s_part = "; ".join(streets)
                    events.append({
                        'category': 'water',
                        'title_sr': f"Kvar na vodovodu: {m_part}",
                        'description_sr': f"Opština: {m_part}\nUlice bez vode: {s_part}",
                        'region': "Beograd",
                        'municipalities': detect_municipalities(m_part),
                        'start_time': now.replace(hour=8, minute=0, second=0),
                        'end_time': now.replace(hour=23, minute=59, second=59),
                        'source_url': url_kvarovi,
                        'hash_id': hashlib.sha256(f"water_fault:{m_part}:{today_str}".encode()).hexdigest(),
                        'translation_status': 'pending',
                        'update_start_time': True,
                    })
    except Exception as e:
        logging.error(f"Error scraping kvarovi-na-mrezi: {e}")

    # 3. Scrape vesti (news / announcements)
    url_vesti = "https://www.bvk.rs/vesti/"
    try:
        async with session.get(url_vesti, headers=HEADERS, timeout=15) as resp:
            if resp.status == 200:
                soup = BeautifulSoup(await resp.text(), 'lxml')
                for article in soup.select('article, .post, .entry, .news-item'):
                    h = article.find(['h2', 'h3', 'h4'])
                    if not h: continue
                    t_text = h.get_text(separator=' ', strip=True)
                    if len(t_text) < 15 or any(ignore in t_text.lower() for ignore in ['информациј', 'сервисни центар', 'акредитациј', 'заштита података', 'доступност']):
                        continue
                    desc = article.get_text(separator=' ', strip=True)
                    s_date, e_date = parse_dates(t_text + " " + desc)
                    parsed_date = s_date is not None
                    s_date = s_date or datetime.now(TZ)
                    if not e_date: e_date = s_date.replace(hour=23, minute=59)
                    events.append({
                        'category': 'water',
                        'title_sr': t_text[:100],
                        'description_sr': desc,
                        'region': "Beograd",
                        'municipalities': detect_municipalities(t_text + " " + desc),
                        'start_time': s_date.replace(hour=8, minute=0),
                        'end_time': e_date,
                        'source_url': url_vesti,
                        'hash_id': hashlib.sha256(f"water_vesti:{t_text[:50]}".encode()).hexdigest(),
                        'translation_status': 'pending',
                        'update_start_time': parsed_date
                    })
    except Exception as e:
        logging.error(f"Error scraping vesti: {e}")

    return events

async def scrape_transport(session):
    events = []
    list_url = "https://www.bgprevoz.rs/linije/aktuelne-izmene"
    try:
        async with session.get(list_url, headers=HEADERS, timeout=30) as resp:
            if resp.status != 200:
                logging.error(f"Transport list {list_url} returned status {resp.status}")
                return events
            soup = BeautifulSoup(await resp.text(), 'lxml')
            links = set()
            for a in soup.find_all('a', href=re.compile(r'/linije/aktuelne-izmene/\d+$')):
                url = a['href']
                if not url.startswith('http'): url = "https://www.bgprevoz.rs" + url
                links.add(url)
            
            sem = asyncio.Semaphore(1)
            
            async def fetch_article(url):
                async with sem:
                    await asyncio.sleep(1.5)
                    for attempt in range(3):
                        try:
                            async with session.get(url, headers=HEADERS, timeout=20) as d_resp:
                                if d_resp.status != 200:
                                    if attempt == 2:
                                        logging.warning(f"Transport article {url} returned status {d_resp.status}")
                                    await asyncio.sleep(2)
                                    continue
                                d_soup = BeautifulSoup(await d_resp.text(), 'lxml')
                                title = d_soup.find('h1')
                                title_text = title.get_text(strip=True) if title else "Transport alert"
                                
                                content = d_soup.find('div', class_='editor')
                                description = content.get_text(separator=' ', strip=True) if content else ""
                                if not description:
                                    main_content = d_soup.find('div', class_='max-w-6xl')
                                    description = main_content.get_text(separator=' ', strip=True) if main_content else ""
                                if not description:
                                    description = title_text
                                
                                return {
                                    'category': 'transport',
                                    'title_sr': title_text,
                                    'description_sr': description,
                                    'region': "Beograd",
                                    'municipalities': detect_municipalities(title_text + " " + description),
                                    'start_time': datetime.now(TZ),
                                    'end_time': datetime.now(TZ) + timedelta(days=2),
                                    'source_url': url,
                                    'hash_id': hashlib.sha256(url.encode()).hexdigest(),
                                    'update_start_time': True
                                }
                        except Exception as e:
                            if attempt == 2:
                                logging.warning(f"Timeout/Error parsing transport article {url} after 3 attempts: {e}")
                            else:
                                await asyncio.sleep(2)
                    return None

            tasks = [fetch_article(url) for url in links]
            results = await asyncio.gather(*tasks)
            for res in results:
                if res:
                    events.append(res)
                    
    except Exception as e: 
        logging.error(f"Transport list error: {type(e).__name__}: {e}")
    return events

async def scrape_traffic_official(session):
    events = []
    base = "https://www.bgsaobracaj.rs"
    for p in range(0, 3):
        url = f"{base}/vesti?page={p}"
        try:
            async with session.get(url, headers=HEADERS, timeout=15) as resp:
                if resp.status != 200:
                    logging.warning(f"Traffic list HTTP {resp.status} for {url}")
                    continue
                soup = BeautifulSoup(await resp.text(), 'lxml')
                # Site redesign (Nov 2026): posts are <article class="civic-news-card">.
                for post in soup.select('article.civic-news-card'):
                    title_a = post.select_one('.civic-news-card__title a') or post.select_one('h2 a')
                    if not title_a:
                        continue
                    t_text = title_a.get_text(strip=True)
                    href = title_a.get('href') or url
                    if href.startswith('/'):
                        href = base + href
                    time_el = post.select_one('time[datetime]')
                    date_el = post.select_one('.civic-news-card__date')
                    pub_date = (time_el.get('datetime') if time_el else None) or (date_el.get_text(strip=True) if date_el else "")
                    s_pub, _ = parse_dates(pub_date)
                    s_date, e_date = (s_pub or datetime.now(TZ)), None
                    excerpt_el = post.select_one('.civic-news-card__excerpt')
                    desc = excerpt_el.get_text(" ", strip=True) if excerpt_el else post.get_text(" ", strip=True)
                    s_in = None
                    try:
                        async with session.get(href, headers=HEADERS, timeout=8) as in_resp:
                            if in_resp.status != 200:
                                raise RuntimeError(f"HTTP {in_resp.status}")
                            in_soup = BeautifulSoup(await in_resp.text(), 'lxml')
                            content_el = in_soup.select_one('.entry-content, article .content, article')
                            itxt = content_el.get_text(" ", strip=True) if content_el else in_soup.get_text(" ", strip=True)
                            s_in, e_in = parse_dates(itxt)
                            if s_in: s_date = s_in
                            if e_in: e_date = e_in
                            if content_el:
                                desc = content_el.get_text(" ", strip=True)[:2000]
                    except Exception as e:
                        logging.warning(f"Traffic detail error {href}: {type(e).__name__}: {e}")
                    # Guard against dates picked from page footers/unrelated text.
                    if e_date and (e_date < s_date or e_date > s_date + timedelta(days=180)):
                        e_date = None
                    events.append({'category': 'traffic', 'title_sr': t_text, 'description_sr': desc, 'region': "Beograd", 'municipalities': detect_municipalities(t_text), 'start_time': s_date.replace(hour=7, minute=0, second=0, microsecond=0), 'end_time': e_date, 'source_url': href, 'hash_id': hashlib.sha256(f"traffic:{t_text}:{s_date.date()}".encode()).hexdigest(), 'update_start_time': bool(s_pub or s_in)})
        except Exception as e:
            logging.warning(f"Traffic list error {url}: {type(e).__name__}: {e}")
    return events

async def scrape_connectivity(session):
    urls = [
        ("https://sbb.rs/podrska/vesti-i-informacije/", "SBB"),
        ("https://mts.rs/Vesti", "MTS"),
        ("https://www.yettel.rs/sr/privatni/podrska/vesti", "Yettel")
    ]
    events = []
    for url, provider in urls:
        try:
            async with session.get(url, headers=HEADERS, timeout=15) as resp:
                soup = BeautifulSoup(await resp.text(), 'lxml')
                items = soup.find_all(['article', 'div'], class_=re.compile(r'post|news|item', re.I))
                for item in items[:10]:
                    title_tag = item.find(['h2', 'h3', 'h4', 'a'], class_=re.compile(r'title', re.I))
                    if not title_tag: continue
                    t_text = title_tag.get_text(strip=True)
                    if any(kw.lower() in t_text.lower() for kw in CONNECTIVITY_KEYWORDS):
                        link = title_tag['href'] if title_tag.name == 'a' and title_tag.has_attr('href') else url
                        if link.startswith('/'): link = "/".join(url.split('/')[:3]) + link
                        s_date, _ = parse_dates(item.get_text())
                        s_date = s_date or datetime.now(TZ)
                        events.append({
                            'category': 'connectivity',
                            'title_sr': f"Internet ({provider}): {t_text}",
                            'description_sr': f"Obaveštenje operatera {provider} o radovima ili smetnjama na mreži.",
                            'region': "Beograd",
                            'municipalities': detect_municipalities(t_text),
                            'start_time': s_date,
                            'end_time': s_date + timedelta(days=1),
                            'source_url': link,
                            'hash_id': hashlib.sha256(f"conn:{provider}:{t_text}:{s_date.date()}".encode()).hexdigest()
                        })
        except: pass
    return events

async def scrape_heating(session):
    url = "https://beoelektrane.co.rs/poremecaji-u-snabdevanju/"
    events = []
    try:
        async with session.get(url, headers=HEADERS, timeout=20) as resp:
            if resp.status != 200:
                logging.warning(f"Heating HTTP {resp.status}")
                return events
            soup = BeautifulSoup(await resp.text(), 'lxml')
            # The page is one report block, not a list of posts: it lists current
            # heating outages as plain text inside a single <article>.
            article = soup.select_one('article') or soup.select_one('.content')
            if not article:
                logging.warning("Heating: no article/content block found")
                return events
            text = article.get_text(" ", strip=True)
            if "prekid" not in text.lower():
                logging.info("Heating: no current outage report")
                return events
            now = datetime.now(TZ)
            start = now.replace(minute=0, second=0, microsecond=0)
            events.append({
                'category': 'heating',
                'title_sr': "Грејање: тренутни прекид у испоруци топлотне енергије",
                'description_sr': text,
                'region': "Beograd",
                'municipalities': detect_municipalities(text),
                'start_time': start,
                'end_time': start.replace(hour=23, minute=59, second=59),
                'source_url': url,
                'hash_id': hashlib.sha256(f"heat:{start.date()}".encode()).hexdigest(),
                'update_start_time': True,
            })
    except Exception as e:
        logging.error(f"Heating error: {type(e).__name__}: {e}")
    return events

async def scrape_air_quality(session):
    url = "https://www.beoeko.com/"
    events = []
    try:
        async with session.get(url, headers=HEADERS, timeout=15) as resp:
            if resp.status != 200:
                logging.warning(f"Air quality HTTP {resp.status}")
                return events
            soup = BeautifulSoup(await resp.text(), 'lxml')
            now = datetime.now(TZ)
            today_str = now.strftime('%Y-%m-%d')
            
            cards = soup.select('.portal-status-card')
            for card in cards:
                text = card.get_text(separator=' ', strip=True)
                if "KVALITET VAZDUHA" in text.upper():
                    b_tag = card.find('b')
                    val = b_tag.get_text(strip=True) if b_tag else "N/A"
                    val_upper = val.upper().rstrip('!')
                    
                    aq_map = {
                        "ODLIČAN": ("ОТЛИЧНОЕ", "Excellent"),
                        "DOBAR": ("ХОРОШЕЕ", "Good"),
                        "PRIHVATLJIV": ("ПРИЕМЛЕМОЕ", "Acceptable"),
                        "ZADOVOLJAJUĆI": ("УДОВЛЕТВОРИТЕЛЬНОЕ", "Satisfactory"),
                        "UPOZORARAYUĆI": ("ТРЕВОЖНОЕ", "Warning"),
                        "LOŠ": ("ПЛОХОЕ", "Poor"),
                        "VRLO LOŠ": ("ОЧЕНЬ ПЛОХОЕ", "Very Poor"),
                        "ZAGAĐEN": ("ЗАГРЯЗНЕННОЕ", "Polluted"),
                        "JAKO ZAGAĐEN": ("СИЛЬНО ЗАГРЯЗНЕННОЕ", "Heavily Polluted"),
                        "UMEREN": ("УМЕРЕННОЕ", "Moderate"),
                        "SREDNJI": ("СРЕДНЕЕ", "Moderate"),
                        "NIZAK": ("НИЗКОЕ", "Low")
                    }
                    ru_val, en_val = aq_map.get(val_upper, (val, val))
                    
                    title_sr = f"Квалитет ваздуха: {val}"
                    title_ru = f"Качество воздуха: {ru_val}"
                    title_en = f"Air Quality: {en_val}"
                    desc_sr = f"Kvalitet vazduha na teritoriji Beograda je {val}."
                    desc_ru = f"Качество воздуха на территории Белграда: {ru_val.lower()}."
                    desc_en = f"Air quality in the territory of Belgrade is {en_val.lower()}."
                    
                    events.append({
                        'category': 'ecology',
                        'title_sr': title_sr,
                        'title_ru': title_ru,
                        'title_en': title_en,
                        'description_sr': desc_sr,
                        'description_ru': desc_ru,
                        'description_en': desc_en,
                        'region': "Beograd",
                        'municipalities': MUNICIPALITIES,
                        'start_time': now.replace(hour=0, minute=0, second=0),
                        'end_time': now.replace(hour=23, minute=59, second=59),
                        'source_url': url,
                        'hash_id': hashlib.sha256(f"air_quality_{today_str}".encode()).hexdigest(),
                        'translation_status': 'success',
                        'update_start_time': True
                    })
                    
                elif "NIVO UV ZRAČENJA" in text.upper():
                    b_tag = card.find('b')
                    val = b_tag.get_text(strip=True) if b_tag else "N/A"
                    val_upper = val.upper().rstrip('!')
                    
                    uv_map = {
                        "NIZAK": ("НИЗКОЕ", "Low"),
                        "SREDNJI": ("СРЕДНЕЕ", "Moderate"),
                        "VISOK": ("ВЫСОКОЕ", "High"),
                        "VRLO VISOK": ("ОЧЕНЬ ВЫСОКОЕ", "Very High"),
                        "EKSTREMNO VISOK": ("ЭКСТРЕМАЛЬНО ВЫСОКОЕ", "Extreme")
                    }
                    ru_val, en_val = uv_map.get(val_upper, (val, val))
                    
                    title_sr = f"УФ зрачење: {val}"
                    title_ru = f"УФ-излучение: {ru_val}"
                    title_en = f"UV Radiation: {en_val}"
                    desc_sr = f"Nivo UV zračenja u Beogradu je {val}."
                    desc_ru = f"Уровень ультрафиолетового излучения в Белграде: {ru_val.lower()}."
                    desc_en = f"Ultraviolet radiation level in Belgrade is {en_val.lower()}."
                    
                    events.append({
                        'category': 'ecology',
                        'title_sr': title_sr,
                        'title_ru': title_ru,
                        'title_en': title_en,
                        'description_sr': desc_sr,
                        'description_ru': desc_ru,
                        'description_en': desc_en,
                        'region': "Beograd",
                        'municipalities': MUNICIPALITIES,
                        'start_time': now.replace(hour=0, minute=0, second=0),
                        'end_time': now.replace(hour=23, minute=59, second=59),
                        'source_url': url,
                        'hash_id': hashlib.sha256(f"uv_radiation_{today_str}".encode()).hexdigest(),
                        'translation_status': 'success',
                        'update_start_time': True
                    })
    except Exception as e:
        logging.error(f"Error scraping air quality: {e}")
    return events

async def translator_pass(conn):
    models = ["qwen/qwen3.8-27b", "openai/gpt-oss-120b"]

    # A row left in 'processing' after a crash/restart would never be retried;
    # put stale 'processing' rows back into the queue.
    await conn.execute("""
        UPDATE events
        SET translation_status='pending', next_attempt_at=now()
        WHERE translation_status='processing'
          AND (next_attempt_at IS NULL OR next_attempt_at <= now())
          AND created_at < now() - interval '10 minutes'
    """)

    # Queue: pending events ready for translation OR failed events within retry budget, past their backoff time
    events = await conn.fetch("""
        SELECT id, title_sr, description_sr, attempts
        FROM events
        WHERE translation_status IN ('pending', 'failed')
          AND next_attempt_at IS NOT NULL AND next_attempt_at <= now()
          AND attempts < $1
        ORDER BY created_at ASC
        LIMIT 10
    """, MAX_TRANSLATION_ATTEMPTS)

    for e in events:
        if len(e['description_sr'] or "") > 10000:
            logging.warning(f"Skipping translation for event {e['id']} due to length ({len(e['description_sr'])} chars > 10000)")
            await conn.execute(
                "UPDATE events SET translation_status='skipped', attempts=$1, next_attempt_at=NULL, last_error=$2 WHERE id=$3",
                MAX_TRANSLATION_ATTEMPTS, "description too long (>10000 chars)", e['id'])
            continue
        logging.info(f"Translating event {e['id']}")
        await conn.execute("UPDATE events SET translation_status='processing' WHERE id=$1", e['id'])
        success = False
        last_err = None

        for model in models:
            try:
                t_ru, t_en, d_ru, d_en = await translate_event(e['title_sr'], e['description_sr'], model=model)

                if t_ru and t_en and d_ru and d_en:
                    await conn.execute("UPDATE events SET title_ru=$1, title_en=$2, description_ru=$3, description_en=$4, translation_status='success', attempts=0, next_attempt_at=NULL, last_error=NULL WHERE id=$5", t_ru, t_en, d_ru, d_en, e['id'])
                    logging.info(f"Success with model {model} for event {e['id']}")
                    success = True
                    break # Exit model loop on success
                else:
                    raise Exception("Empty translation")
            except Exception as ex:
                err_msg = str(ex)
                if "429" in err_msg or "rate_limit" in err_msg.lower():
                    logging.warning(f"Model {model} rate limited (429) for event {e['id']}, will back off")
                else:
                    logging.error(f"Translation error with {model} for event {e['id']}: {ex}")
                last_err = f"{model}: {err_msg}"

        attempts_after = (e['attempts'] or 0) + 1
        if not success:
            delay = min(BASE_BACKOFF_SECONDS * (2 ** max(attempts_after - 1, 0)), MAX_BACKOFF_SECONDS)
            next_attempt = datetime.now(TZ) + timedelta(seconds=delay)
            new_status = 'dead' if attempts_after >= MAX_TRANSLATION_ATTEMPTS else 'failed'
            await conn.execute("UPDATE events SET translation_status=$1, attempts=$2, last_error=$3, next_attempt_at=$4 WHERE id=$5",
                               new_status, attempts_after, last_err, next_attempt, e['id'])
            logging.info(f"Could not translate event {e['id']} with any model, attempts={attempts_after}, status={new_status}, next attempt in {delay:.0f}s")

        await asyncio.sleep(30)

async def run_translator():
    while True:
        conn = None
        try:
            conn = await asyncpg.connect(DB_URL)
            while True:
                await translator_pass(conn)
                await asyncio.sleep(60) # 1 minute interval
        except Exception as e:
            logging.error(f"Translator loop error: {type(e).__name__}: {e}; reconnecting in 30s")
            await asyncio.sleep(30)
        finally:
            if conn is not None:
                try:
                    await conn.close()
                except Exception:
                    pass

async def run_scraper():
    while True:
        conn = None
        try:
            conn = await asyncpg.connect(DB_URL)
            async with aiohttp.ClientSession() as session:
                while True:
                    logging.info("Scrape cycle starting...")
                    # connectivity is intentionally not collected: SBB/MTS/Yettel pages
                    # changed or return 404 (2026-12-04) and the category is not shown in UI.
                    tasks = [scrape_electricity(session), scrape_water(session), scrape_transport(session), scrape_traffic_official(session), scrape_heating(session), scrape_air_quality(session)]
                    results = await asyncio.gather(*tasks)
                    for sublist in results:
                        for e in sublist: await save_event(conn, e)
                    await conn.execute("""INSERT INTO system_stats (key, val_ts) VALUES ('last_scrape', CURRENT_TIMESTAMP) ON CONFLICT (key) DO UPDATE SET val_ts = CURRENT_TIMESTAMP""")
                    logging.info("Scrape cycle complete.")
                    await asyncio.sleep(600) # 10 minutes interval
        except Exception as e:
            logging.error(f"Scraper loop error: {type(e).__name__}: {e}; restarting in 60s")
            await asyncio.sleep(60)
        finally:
            if conn is not None:
                try:
                    await conn.close()
                except Exception:
                    pass

if __name__ == "__main__":
    loop = asyncio.get_event_loop()
    loop.create_task(run_translator())
    loop.run_until_complete(run_scraper())
