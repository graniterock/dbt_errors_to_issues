import os
import json
import requests
import pandas as pd
from datetime import datetime
from dotenv import load_dotenv
import snowflake.connector
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.backends import default_backend

# ─────────────────────────────────────────────
# CONFIGURATION
# ─────────────────────────────────────────────
dry_run = True  # Set to False to update GitHub
refresh_dynamic_tables = False  # Set to True to rebuild dynamic table list

load_dotenv()

SNOWFLAKE_CONFIG = {
    "user": os.getenv("SNOWFLAKE_DBT_USER"),
    
    "account": os.getenv("SNOWFLAKE_ACCOUNT"),
    "warehouse": os.getenv("SNOWFLAKE_WAREHOUSE")
}
PRIVATE_KEY_PATH = os.getenv("SNOWFLAKE_PRIVATE_KEY_PATH")
PRIVATE_KEY_PASSPHRASE = os.getenv("SNOWFLAKE_PRIVATE_KEY_PASSPHRASE").encode()

with open(PRIVATE_KEY_PATH, "rb") as key_file:
    p_key = serialization.load_pem_private_key(
        key_file.read(),
        password=PRIVATE_KEY_PASSPHRASE,
        backend=default_backend()
    )

SNOWFLAKE_CONFIG["private_key"] = p_key.private_bytes(
    encoding=serialization.Encoding.DER,
    format=serialization.PrivateFormat.PKCS8,
    encryption_algorithm=serialization.NoEncryption()
)

GITHUB_CONFIG = {
    "token": os.getenv("GITHUB_API_TOKEN"),
    "repo_owner": "graniterock",
    "repo_name": "dbt_cloud"
}

# ─────────────────────────────────────────────
# FILES
# ─────────────────────────────────────────────
STATE_FILE = "previous_dynamic_table_state.json"
DYNAMIC_TABLE_CACHE_FILE = "cached_dynamic_tables.json"

if os.path.exists(STATE_FILE):
    with open(STATE_FILE, "r") as f:
        previous_state = json.load(f)
else:
    previous_state = {}

# ─────────────────────────────────────────────
# REFRESH DYNAMIC TABLE CACHE
# ─────────────────────────────────────────────
if refresh_dynamic_tables or not os.path.exists(DYNAMIC_TABLE_CACHE_FILE):
    print("🔄 Refreshing list of dynamic tables across all databases...")
    conn = snowflake.connector.connect(**SNOWFLAKE_CONFIG)
    cursor = conn.cursor()
    cursor.execute("SHOW DATABASES")
    all_dbs = [row[1] for row in cursor.fetchall()]

    dynamic_tables = []
    for db in all_dbs:
        try:
            cursor.execute(f"""
                SELECT TABLE_SCHEMA, TABLE_NAME
                FROM {db}.INFORMATION_SCHEMA.DYNAMIC_TABLES
            """)
            for schema, table in cursor.fetchall():
                dynamic_tables.append({
                    "database": db,
                    "schema": schema,
                    "table": table
                })
        except Exception as e:
            print(f"⚠️ Skipping {db}: {e}")

    cursor.close()
    conn.close()

    with open(DYNAMIC_TABLE_CACHE_FILE, "w") as f:
        json.dump(dynamic_tables, f, indent=2)
else:
    with open(DYNAMIC_TABLE_CACHE_FILE, "r") as f:
        dynamic_tables = json.load(f)

# ─────────────────────────────────────────────
# FETCH STATUS FOR CACHED DYNAMIC TABLES
# ─────────────────────────────────────────────
conn = snowflake.connector.connect(**SNOWFLAKE_CONFIG)
cursor = conn.cursor()
rows = []

for dt in dynamic_tables:
    db, schema, table = dt["database"], dt["schema"], dt["table"]
    try:
        cursor.execute(f"""
            SELECT
                '{db}' AS database_name,
                '{schema}' AS table_schema,
                '{table}' AS table_name,
                LAST_REFRESH_STATE,
                LAST_REFRESH_REASON
            FROM {db}.{schema}.{table}
        """)
        result = cursor.fetchone()
        if result:
            rows.append((db, schema, table, result[0], result[1]))
    except Exception as e:
        print(f"⚠️ Skipping {db}.{schema}.{table}: {e}")

cursor.close()
conn.close()

df = pd.DataFrame(
    rows,
    columns=["database_name", "table_schema", "table_name", "refresh_state", "reason"]
)
df["refresh_state"] = df["refresh_state"].fillna("UNKNOWN")
df["reason"] = df["reason"].fillna("")

# ─────────────────────────────────────────────
# GITHUB ISSUE MANAGEMENT
# ─────────────────────────────────────────────
headers = {
    "Authorization": f"Bearer {GITHUB_CONFIG['token']}",
    "Accept": "application/vnd.github.v3+json"
}
issues_url = f"https://api.github.com/repos/{GITHUB_CONFIG['repo_owner']}/{GITHUB_CONFIG['repo_name']}/issues"
open_issues = requests.get(issues_url, headers=headers, params={"state": "open"}).json()

def find_existing_issue(key):
    for issue in open_issues:
        if issue["title"] == f"❌ Dynamic Table Failed: {key}":
            return issue
    return None

# ─────────────────────────────────────────────
# COMPARE STATES & HANDLE ISSUES
# ─────────────────────────────────────────────
updated_state = {}
log = []

for _, row in df.iterrows():
    db, schema, table, state, reason = row["database_name"], row["table_schema"], row["table_name"], row["refresh_state"], row["reason"]
    key = f"{db}.{schema}.{table}"
    prev_state = previous_state.get(key, "UNKNOWN")
    updated_state[key] = state

    if state in ("FAILED", "UPSTREAM_FAILED") and prev_state not in ("FAILED", "UPSTREAM_FAILED"):
        msg = f"🔴 {'[DRY RUN] ' if dry_run else ''}Would create issue for failure: {key}"
        if not dry_run:
            issue_data = {
                "title": f"❌ Dynamic Table Failed: {key}",
                "body": f"**Database:** `{db}`\n**Schema:** `{schema}`\n**Table:** `{table}`\n\n**Status:** `{state}`\n**Reason:** {reason}\n\nDetected at `{datetime.utcnow().isoformat()} UTC`",
                "labels": ["dynamic-table", "snowflake", "failure"]
            }
            requests.post(issues_url, headers=headers, json=issue_data)
            msg = f"🔴 Created issue for failure: {key}"
        log.append(msg)

    elif state == "SUCCEEDED" and prev_state in ("FAILED", "UPSTREAM_FAILED"):
        issue = find_existing_issue(key)
        if issue:
            msg = f"🟢 {'[DRY RUN] ' if dry_run else ''}Would close issue for recovery: {key}"
            if not dry_run:
                comment_data = {"body": f"✅ Table `{key}` recovered at `{datetime.utcnow().isoformat()} UTC`."}
                requests.post(issue["comments_url"], headers=headers, json=comment_data)
                requests.patch(issue["url"], headers=headers, json={"state": "closed"})
                msg = f"🟢 Closed issue for recovery: {key}"
            log.append(msg)

# Save new state if not dry run
if not dry_run:
    with open(STATE_FILE, "w") as f:
        json.dump(updated_state, f, indent=2)

# Output results
print("\n".join(log) if log else "✅ No changes detected.")
