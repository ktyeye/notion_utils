import os
import re
import time
from dotenv import load_dotenv
from notion_client import Client
import pprint as pp


load_dotenv()

NOTION_TOKEN = os.getenv("NOTION_TOKEN")
TERMS_DB_ID = os.getenv("TERMS_DB_ID")
SCRIPTS_DB_ID = os.getenv("SCRIPTS_DB_ID")
TARGET_PAGE_IDS = [s.strip() for s in os.getenv("TARGET_PAGE_IDS", "").split(",") if s.strip()]
DRY_RUN = os.getenv("DRY_RUN", "false").lower() == "true"

SLEEP_SEC = 0.35 

notion = Client(auth=NOTION_TOKEN)


TEXTUAL_TYPES = {
    "paragraph","heading_1","heading_2","heading_3",
    "toggle","quote","callout","bulleted_list_item","numbered_list_item","to_do"
}
SKIP_TYPES = {"code","equation","table","synced_block"}  # 코드/수식/표 등은 스킵


def fetch_all_db_rows(db_id):
    result = []
    start_cursor = None
    while True:
        resp = notion.databases.query(database_id=db_id, start_cursor=start_cursor)
        result.extend(resp["results"])
        if not resp.get("has_more"):
            break
        start_cursor = resp.get("next_cursor")
        time.sleep(SLEEP_SEC)

    return result

def fetch_all_block_children(block_id):
    results = []
    start_cursor = None
    while True:
        resp = notion.blocks.children.list(block_id=block_id, start_cursor=start_cursor, page_size=100)
        results.extend(resp["results"])
        if not resp.get("has_more"):
            break
        start_cursor = resp.get("next_cursor")
        time.sleep(SLEEP_SEC)
    return results

def flatten_rich_text_to_plain(rt):
    return "".join([span.get("plain_text","") for span in rt])

def get_page_id(object):
     # url 이나, Description이 있다면 대체 (Description > URL > page_id)
    page_id = object['id']

    props = object.get("properties", {})
    page_id = props.get("URL", {}).get("url", "")

    descriptions =  props.get("Description", {})
    desc = "".join([t.get("plain_text", "") for t in descriptions.get("rich_text", [])]).strip()
    pp.pprint(desc)
    
    if len(desc) > 0:
        page_id = desc

    return page_id

def is_activate(props):
    return props.get("Active", {})["checkbox"]


def is_link_or_mention(span):
    # 이미 링크(href)거나 mention이면 교체 대상 제외
    if span.get("href"):
        return True
    if span.get("type") == "mention":
        return True
    return False

def build_terms():
    rows = fetch_all_db_rows(TERMS_DB_ID)
    terms = []

    for row in rows:     
        props = row.get("properties", {}) 
        if not is_activate(props):
            # 상태 False면 변경 X
            continue
        page_id = get_page_id(row)
        
        name_title = props.get("Name", {})
        name_text = ""
        if name_title.get("type") == "title":
            name_text = "".join([t.get("plain_text", "") for t in name_title.get("title", [])]).strip()

        if not name_text:
            continue
        
        #alias 대응
        aliases_prop = props.get("Aliases", {})
        alias_values = []
        if aliases_prop.get("type") == "multi_select":
            alias_values = [o.get("name", "").strip() for o in aliases_prop.get("multi_select", [])]
        elif aliases_prop.get("type") == "rich_text":
            alias_values = []
            for t in aliases_prop.get("rich_text", []):
                alias_values.extend([s.strip() for s in t.get("plain_text", "").split(",") if s.strip()])

        cand = set([name_text] + alias_values)
        for term in cand:
            if term:
                terms.append((term, page_id))

    terms.sort(key=lambda x: len(x[0]), reverse=True )
    return terms


def build_regex(terms):
    escaped = [re.escape(t[0]) for t in terms]

    pattern = "(" + "|".join(escaped) + ")"

    regex = re.compile(r"(?<![A-Za-z0-9])" + pattern + r"(?![A-Za-z0-9])")
    return regex

def replace_plain_with_mentions(rich_text, matches, term_to_page):
    """
     rich_text 배열을 받아서 plain_text 기준으로 matches 위치에 mention 삽입.
        matches: list of (start, end, term)
    """
    plain = flatten_rich_text_to_plain(rich_text)
    if not matches:
        return rich_text
    
    parts = []
    last = 0
    for (s, e, term) in matches:
        if last < s:
            parts.append(("text", plain[last:s], None))
        parts.append(("mention", plain[s:e], term))
        last = e
    if last < len(plain):
        parts.append(("text", plain[last:], None))

    new_rt = []
    for kind, text, term in parts:
        if not text:
            continue
        if kind == "text":
            new_rt.append({
                "type":"text",
                "text":{"content":text},
                "plain_text": text
            })
        else:  # mention
            page_id = term_to_page[term]
            new_rt.append({
                "type":"mention",
                "mention": {
                    "type":"page",
                    "page": {"id": page_id}
                },
                "plain_text": text
            })
    return new_rt

def main():
    terms = build_terms()
    if not terms:
        print("용어가 없습니다. DB를 확인하세요.")
        return

    term_to_page = {t:pid for (t,pid) in terms}
    regex = build_regex(terms)

    for page_id in TARGET_PAGE_IDS:
        print(f"\n=== Process page {page_id} ===")
        blocks = fetch_all_block_children(page_id)

        for b in blocks:
            btype = b.get("type")
            if btype in SKIP_TYPES:
                continue
            if btype not in TEXTUAL_TYPES:
                # nested children(토글 내부 등)도 처리하려면 재귀로 내려가도록 확장 가능
                continue

            rich = b[btype].get("rich_text", [])
            if not rich:
                continue

            # 이미 링크/멘션만으로 구성된 줄은 스킵(선택)
            has_plain = any(not is_link_or_mention(span) and span.get("plain_text") for span in rich)
            if not has_plain:
                continue

            plain = flatten_rich_text_to_plain(rich)
            hit_positions = []
            used_ranges = []

            # 중복/겹침 방지 + 최장 일치 우선
            # regex는 alternation으로 최장 용어가 먼저 매칭되도록 terms를 정렬해두었음
            for m in regex.finditer(plain):
                term = m.group(0)
                s, e = m.start(), m.end()

                # 이미 선택한 구간과 겹치면 스킵
                if any(not (e <= us or s >= ue) for (us, ue) in used_ranges):
                    continue

                # 너무 짧은 토큰(예: "AI" 같이 오탐이 많은 것)은 Glossary에서 alias 관리로 제어 권장
                hit_positions.append((s, e, term))
                used_ranges.append((s, e))

            if not hit_positions:
                continue

            # 로그
            print(f"- Block {b['id'][:8]}.. hits: {[t for _,_,t in hit_positions]}")

            # 치환
            new_rt = replace_plain_with_mentions(rich, hit_positions, term_to_page)

            if DRY_RUN:
                continue

            # 업데이트
            notion.blocks.update(
                block_id=b["id"],
                **{btype: {"rich_text": new_rt}}
            )
            time.sleep(SLEEP_SEC)

    print("\n완료.")


main()

# print(build_terms())