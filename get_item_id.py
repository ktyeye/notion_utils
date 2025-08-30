import os
from dotenv import load_dotenv
from notion_client import client
import script_parse as sp
import re

load_dotenv()

SCRIPTS_DB_ID= os.getenv("SCRIPTS_DB_ID")

SLEEP_SEC=0.35
notion = sp.notion

def get_db_info():
    rows = sp.fetch_all_db_rows(SCRIPTS_DB_ID)
    scripts = []

    for row in rows:
        page_id = row['id']
        props = row.get("properties", {})

        name_title = props.get("이름", {})
        name_text = ""
        if name_title.get("type") == "title":
            name_text = name_title.get("title", [])[0].get("plain_text", "")
        
        if not name_text:
            continue
        
        scripts.append((name_text, page_id))
    
    return scripts


sp.pp.pprint(get_db_info())


