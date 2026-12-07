import os
import time
from datetime import datetime
from zoneinfo import ZoneInfo

import requests
from bs4 import BeautifulSoup

MY_TZ = ZoneInfo("Asia/Kuala_Lumpur")

APPS_SCRIPT_URL = os.environ.get("APPS_SCRIPT_URL", "").strip()
APPS_SCRIPT_SECRET = os.environ.get("APPS_SCRIPT_SECRET", "").strip()
TEST_PRODUCT = os.environ.get("TEST_PRODUCT", "").strip()

QUEST_URL = "https://quest3plus.bpfk.gov.my/pmo2/content.php"
HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
    "Referer": "https://quest3plus.bpfk.gov.my/pmo2/index.php",
}


def now_my() -> datetime:
    return datetime.now(MY_TZ)


def query_quest_single(search_txt: str, cat: str) -> list[dict]:
    """Hantar carian POST ke QUEST3+ (cat: '1'=Farmaseutikal, '2'=Kosmetik)."""
    payload = {
        "func": "search",
        "searchBy": "1",  # 1 = Nama Produk
        "searchTxt": search_txt,
        "cat": cat,
    }
    try:
        resp = requests.post(QUEST_URL, data=payload, headers=HEADERS, timeout=30)
        resp.raise_for_status()
    except Exception as exc:
        print(f"[QUEST3+] Ralat sambungan bagi '{search_txt}' (cat={cat}): {exc}")
        return []

    soup = BeautifulSoup(resp.text, "html.parser")
    results = []

    for table in soup.find_all("table"):
        rows = table.find_all("tr")
        if len(rows) < 2:
            continue
        # Langkau baris pengepala (header row)
        for tr in rows[1:]:
            cells = [td.get_text(" ", strip=True) for td in tr.find_all(["td", "th"])]
            if len(cells) >= 4:
                reg_no = cells[1].strip()
                prod_name = cells[2].strip()
                holder = cells[3].strip()
                if reg_no.upper().startswith(("MAL", "NOT")):
                    results.append(
                        {
                            "reg_no": reg_no,
                            "product": prod_name,
                            "holder": holder,
                        }
                    )
    return results


def search_product_quest(product_name: str, category_hint: str = "") -> str:
    """Cari produk dalam QUEST3+ dengan cubaan penuh -> 2 perkataan -> 1 perkataan."""
    clean_name = " ".join(product_name.upper().split())
    if not clean_name:
        return ""

    if category_hint.lower().startswith("bukan quest3+"):
        return "Bukan QUEST3+"

    words = clean_name.split()
    queries = [clean_name]
    if len(words) > 2:
        queries.append(" ".join(words[:2]))
    if len(words) > 1:
        queries.append(words[0])

    # Buang pendua sambil kekalkan susunan
    unique_queries = list(dict.fromkeys(queries))

    # Tentukan susunan kategori carian berdasarkan petunjuk Gemini
    if "kosmetik" in category_hint.lower():
        cats = [("2", "Kosmetik"), ("1", "Farmaseutikal")]
    else:
        cats = [("1", "Farmaseutikal"), ("2", "Kosmetik")]

    for q_idx, q_text in enumerate(unique_queries):
        for cat_code, cat_label in cats:
            print(f"[CARI] '{q_text}' dalam kategori {cat_label} (cat={cat_code})...")
            matches = query_quest_single(q_text, cat_code)
            time.sleep(2)  # Jeda 2 saat antara carian

            if matches:
                shortened_note = ""
                if q_idx > 0:
                    shortened_note = f"[Carian dipendekkan kepada '{q_text}'] "

                formatted = []
                for m in matches[:10]:  # Hadkan paparan kepada 10 padanan teratas
                    formatted.append(f"{m['reg_no']} - {m['product']} ({m['holder']})")

                extra = f" (+{len(matches) - 10} lagi)" if len(matches) > 10 else ""
                return f"{shortened_note}Dijumpai ({len(matches)}): " + "; ".join(formatted) + extra

    return (
        f"Tiada padanan ditemui untuk '{clean_name}' "
        "(Nota: Tiada padanan BUKAN bukti produk tidak berdaftar kerana ejaan transkrip radio mungkin berbeza)."
    )


def fetch_pending_rows(date_str: str) -> list[dict]:
    resp = requests.get(
        APPS_SCRIPT_URL,
        params={
            "secret": APPS_SCRIPT_SECRET,
            "action": "pending_quest",
            "date": date_str,
        },
        timeout=30,
    )
    data = resp.json()
    if data.get("status") != "ok":
        raise RuntimeError(f"Apps Script ralat: {data}")
    return data.get("pending", [])


def update_sheet_rows(updates: list[dict]) -> None:
    if not updates:
        return
    resp = requests.post(
        APPS_SCRIPT_URL,
        json={
            "secret": APPS_SCRIPT_SECRET,
            "action": "update_quest",
            "updates": updates,
        },
        timeout=60,
    )
    print(f"[SHEET] Respons kemas kini QUEST3+: {resp.text}")


def main() -> None:
    current = now_my()
    date_str = current.strftime("%Y-%m-%d")
    checked_stamp = current.strftime("%Y-%m-%d %H:%M MYT")

    if TEST_PRODUCT:
        print(f"[MOD UJIAN QUEST3+] Menguji carian produk: '{TEST_PRODUCT}'")
        result = search_product_quest(TEST_PRODUCT, "Farmaseutikal")
        print(f"[KEPUTUSAN UJIAN]\n{result}")
        return

    pending = fetch_pending_rows(date_str)
    print(f"[QUEST3+] Jumlah baris belum disemak pada {date_str}: {len(pending)}")

    if not pending:
        print("[QUEST3+] Tiada baris baharu untuk disemak.")
        return

    updates = []
    for item in pending:
        row_num = item["row"]
        prod = item["product"]
        cat = item.get("category", "")
        print(f"\n--- Baris {row_num}: {prod} ({cat}) ---")
        res_text = search_product_quest(prod, cat)
        print(f"[HASIL] {res_text}")
        updates.append(
            {
                "row": row_num,
                "result": res_text,
                "checked_at": checked_stamp,
            }
        )

    update_sheet_rows(updates)
    print("[SELESAI] Semua semakan QUEST3+ selesai dikemas kini.")


if __name__ == "__main__":
    main()
