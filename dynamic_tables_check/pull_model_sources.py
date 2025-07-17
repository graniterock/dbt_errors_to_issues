#!/usr/bin/env python3
import os
import requests
import csv
import json
from dotenv import load_dotenv

# ─────────────────────────────────────────────
# 🔧 CONFIG
# ─────────────────────────────────────────────
load_dotenv()
GRAPHQL_URL = "https://metadata.cloud.getdbt.com/graphql"
DBT_CLOUD_API_TOKEN = os.getenv("DBT_CLOUD_API_TOKEN")
ENVIRONMENT_ID = 12333
OUTPUT_CSV = "model_sources.csv"

HEADERS = {
    "Authorization": f"Bearer {DBT_CLOUD_API_TOKEN}",
    "Content-Type": "application/json"
}

# ─────────────────────────────────────────────
# 📦 Fetch all models with their upstream source systems
# ─────────────────────────────────────────────
def fetch_all_models_with_sources(env_id):
    after = None
    first = 500
    models = []

    query = """
    query ($environmentId: BigInt!, $first: Int!, $after: String, $types: [AncestorNodeType!]!) {
      environment(id: $environmentId) {
        applied {
          models(first: $first, after: $after) {
            pageInfo {
              hasNextPage
              endCursor
            }
            edges {
              node {
                uniqueId
                name
                ancestors(types: $types) {
                  resourceType
                  name
                  filePath
                }
              }
            }
          }
        }
      }
    }
    """

    while True:
        variables = {
            "environmentId": env_id,
            "first": first,
            "after": after,
            "types": ["Source"]
        }

        response = requests.post(GRAPHQL_URL, headers=HEADERS, json={"query": query, "variables": variables})

        try:
            response.raise_for_status()
        except requests.HTTPError:
            print("❌ Bad request to dbt Metadata API:")
            print(json.dumps(response.json(), indent=2))
            raise

        resp_json = response.json()

        if "errors" in resp_json:
            print("❌ GraphQL Errors:")
            print(json.dumps(resp_json["errors"], indent=2))
            raise RuntimeError("GraphQL query failed.")

        models_data = resp_json.get("data", {}).get("environment", {}).get("applied", {}).get("models")
        if not models_data:
            raise RuntimeError(f"No models found — environment {env_id} may not have been compiled/applied.")

        models.extend(models_data["edges"])

        if models_data["pageInfo"]["hasNextPage"]:
            after = models_data["pageInfo"]["endCursor"]
        else:
            break

        results = []
        for edge in models:
            node = edge["node"]

            source_systems = set()

            for ancestor in node.get("ancestors", []):
                if ancestor.get("resourceType") == "source":
                    file_path = ancestor.get("filePath", "")
                    if file_path.startswith("models/sources/"):
                        parts = file_path.split("/")
                        if len(parts) > 2:
                            source_systems.add(parts[2])  # extract folder name under models/sources

            results.append({
                "model_name": node["name"],
                "source_systems": ", ".join(sorted(source_systems)) if source_systems else ""
            })

    return results

# ─────────────────────────────────────────────
# 📄 Write to CSV
# ─────────────────────────────────────────────
def write_to_csv(data, filename):
    with open(filename, "w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=["model_name", "source_systems"])
        writer.writeheader()
        writer.writerows(data)
    print(f"✅ Exported {len(data)} models to {filename}")

# ─────────────────────────────────────────────
# 🚀 Main
# ─────────────────────────────────────────────
if __name__ == "__main__":
    print(f"📡 Fetching models from environment {ENVIRONMENT_ID}...")
    models = fetch_all_models_with_sources(ENVIRONMENT_ID)
    write_to_csv(models, OUTPUT_CSV)
