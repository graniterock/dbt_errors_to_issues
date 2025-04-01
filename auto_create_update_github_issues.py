#!/usr/bin/env python3

import os
import json
import requests
import argparse
import webbrowser
from datetime import datetime
from dotenv import load_dotenv
from colorama import init, Fore, Style

# Load environment variables
load_dotenv()

DBT_CLOUD_API_TOKEN = os.getenv("DBT_CLOUD_API_TOKEN")
DBT_CLOUD_ACCOUNT_ID = os.getenv("DBT_CLOUD_ACCOUNT_ID")
GITHUB_API_TOKEN = os.getenv("GITHUB_API_TOKEN")
GITHUB_REPO = os.getenv("GITHUB_REPO", "graniterock/dbt_cloud")

# Mapping from environment ID to project ID
ENVIRONMENT_PROJECT_MAP = {
    12333: 4991  # example mapping; add additional entries as needed
}

ENVIRONMENT_IDS = list(ENVIRONMENT_PROJECT_MAP.keys())
GITHUB_OWNER, GITHUB_REPO_NAME = GITHUB_REPO.split("/")

# API headers
HEADERS = {
    "Authorization": f"Bearer {DBT_CLOUD_API_TOKEN}",
    "Content-Type": "application/json"
}

GITHUB_HEADERS = {
    "Accept": "application/vnd.github+json",
    "Authorization": f"Bearer {GITHUB_API_TOKEN}"
}

TRACKING_FILE = ".dbt_discovery_tracker.json"
init(autoreset=True)

# GraphQL queries
MODEL_QUERY = """
query PaginatedModels($environmentId: BigInt!, $first: Int!, $after: String) {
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
            executionInfo {
              lastRunStatus
              lastRunId
              lastSuccessRunId
              executeCompletedAt
              lastRunError
            }
          }
        }
      }
    }
  }
}
"""

TEST_QUERY = """
query PaginatedTests($environmentId: BigInt!, $first: Int!, $after: String) {
  environment(id: $environmentId) {
    applied {
      tests(first: $first, after: $after) {
        pageInfo {
          hasNextPage
          endCursor
        }
        edges {
          node {
            uniqueId
            name
            executionInfo {
              lastRunStatus
              lastRunId
              lastSuccessRunId
              executeCompletedAt
              lastRunError
            }
          }
        }
      }
    }
  }
}
"""

def fetch_paginated_items(env_id, entity_type, query):
    """Fetch all paginated models/tests from the dbt Discovery API."""
    url = "https://metadata.cloud.getdbt.com/graphql"
    all_items, has_next, after_cursor = [], True, None

    while has_next:
        variables = {
            "environmentId": env_id,
            "first": 500,
            "after": after_cursor
        }
        response = requests.post(url, headers=HEADERS, json={"query": query, "variables": variables})
        response.raise_for_status()
        data = response.json()["data"]["environment"]["applied"][entity_type]

        for edge in data["edges"]:
            item = edge["node"]
            item["type"] = entity_type[:-1]  # e.g. "models" → "model"
            item["environment_id"] = env_id
            item["project_id"] = ENVIRONMENT_PROJECT_MAP.get(env_id, "1")
            all_items.append(item)

        has_next = data["pageInfo"]["hasNextPage"]
        after_cursor = data["pageInfo"].get("endCursor")

    return all_items

def create_issue_title(item):
    return item["name"]

def get_run_url(account_id, project_id, run_id):
    return f"https://cloud.getdbt.com/deploy/{account_id}/projects/{project_id}/runs/{run_id}/" if run_id else None

def load_tracker():
    if os.path.exists(TRACKING_FILE):
        with open(TRACKING_FILE, "r") as f:
            return json.load(f)
    return {}

def save_tracker(data):
    with open(TRACKING_FILE, "w") as f:
        json.dump(data, f, indent=2)

def get_issues_by_state(state):
    url = f"https://api.github.com/repos/{GITHUB_OWNER}/{GITHUB_REPO_NAME}/issues?state={state}&per_page=100"
    resp = requests.get(url, headers=GITHUB_HEADERS)
    resp.raise_for_status()
    return resp.json()

def get_open_issues():
    return get_issues_by_state("open")

def get_closed_issues():
    return get_issues_by_state("closed")

def create_or_update_issue(item, open_issues):
    closed_issues = get_closed_issues()
    unique_id = item["uniqueId"]
    name = item["name"]
    error = item["executionInfo"].get("lastRunError") or "No error message"
    status = item["executionInfo"].get("lastRunStatus")
    executed_at = item["executionInfo"].get("executeCompletedAt")
    last_run_id = item["executionInfo"].get("lastRunId")
    item_type = item.get("type", "model")
    env_id = item.get("environment_id", "production")
    project_id = item.get("project_id", "1")

    title = create_issue_title(item)
    existing = next((i for i in open_issues if i["title"] == title), None)

    if existing and any(label["name"].lower() == "ignore" for label in existing.get("labels", [])):
        print(Fore.YELLOW + f"Skipping ignored issue: {title}")
        return None

    model_url = f"https://cloud.getdbt.com/explore/{DBT_CLOUD_ACCOUNT_ID}/environments/{env_id}/details/{unique_id}"
    run_url = get_run_url(DBT_CLOUD_ACCOUNT_ID, project_id, last_run_id)

    related_closed = [
        issue for issue in closed_issues
        if name.lower() in issue["title"].lower()
        and not any(label["name"].lower() == "ignore_testing" for label in issue.get("labels", []))
    ]

    related_links = (
        "\n\n**Previous Related Issues:**\n" +
        "\n".join(f"- [#{issue['number']}]({issue['html_url']}) - {issue.get('title', '')}" for issue in related_closed)
        if related_closed else ""
    )

    if status in ["error", "warn", "fail"]:
        if existing:
            print(Fore.CYAN + f"Updating existing issue: {title}")
            comment = {
                "body": (
                    f"**Ongoing Failure**\n\n"
                    f"Status: {status}\n"
                    f"Executed at: {executed_at}\n"
                    f"[Model Link]({model_url})\n"
                    f"[Run Link]({run_url})\n\n"
                    f"```\n{error}\n```"
                )
            }
            requests.post(existing["comments_url"], headers=GITHUB_HEADERS, json=comment)
            return title
        else:
            print(Fore.RED + f"Creating new issue: {title}")
            labels = ["New Run Failure"]
            if item_type == "test":
                labels.append(
                    "Test Failure" if status == "error" else
                    "Test Warning" if status == "warn" else
                    "Test Fail"
                )
            else:
                labels.append("Model Failure")

            issue = {
                "title": title,
                "body": (
                    f"**Initial Failure**\n\n"
                    f"Type: {item_type.capitalize()}\n"
                    f"Status: {status}\n"
                    f"Executed at: {executed_at}\n"
                    f"[Model Link]({model_url})\n"
                    f"[Run Link]({run_url})\n\n"
                    f"```\n{error}\n```"
                    + related_links
                ),
                "labels": labels
            }
            url = f"https://api.github.com/repos/{GITHUB_OWNER}/{GITHUB_REPO_NAME}/issues"
            requests.post(url, headers=GITHUB_HEADERS, json=issue)
            return title

    return None

def mark_successful_if_fixed(item, tracked, open_issues, recovered):
    unique_id = item["uniqueId"]
    status = item["executionInfo"].get("lastRunStatus")
    executed_at = item["executionInfo"].get("executeCompletedAt")
    title = create_issue_title(item)
    existing = next((i for i in open_issues if i["title"] == title), None)

    if existing and status == "success":
        print(Fore.GREEN + f"{item['type'].capitalize()} recovered: {title}")
        comment = {
            "body": f"**Recent Successful Run**\n\nExecuted at: {executed_at}\n{item['type'].capitalize()} is now running successfully."
        }
        requests.post(existing["comments_url"], headers=GITHUB_HEADERS, json=comment)
        issue_url = f"https://api.github.com/repos/{GITHUB_OWNER}/{GITHUB_REPO_NAME}/issues/{existing['number']}"
        requests.patch(issue_url, headers=GITHUB_HEADERS, json={"labels": ["Recent Successful Run"]})
        tracked[unique_id] = status
        recovered.append(item["name"])
        return True

    return False

def main(test_mode=False, check_recoveries_only=False):
    tracked = load_tracker()
    all_models, all_tests = [], []

    for env_id in ENVIRONMENT_IDS:
        all_models.extend(fetch_paginated_items(env_id, "models", MODEL_QUERY))
        all_tests.extend(fetch_paginated_items(env_id, "tests", TEST_QUERY))

    items = all_models + all_tests
    open_issues = get_open_issues()

    updated, created, updated_issues, recovered = set(), [], [], []

    if not check_recoveries_only:
        for item in items:
            status = item["executionInfo"].get("lastRunStatus")
            if status in ["error", "warn", "fail"]:
                updated_title = create_or_update_issue(item, open_issues)
                if updated_title:
                    if any(issue["title"] == updated_title for issue in open_issues):
                        updated_issues.append(updated_title)
                    else:
                        created.append(updated_title)
                    updated.add(item["uniqueId"])
                    tracked[item["uniqueId"]] = status
                if test_mode:
                    break

    for item in items:
        if item["uniqueId"] not in updated and item["executionInfo"].get("lastRunStatus") != "skipped":
            mark_successful_if_fixed(item, tracked, open_issues, recovered)

    save_tracker(tracked)

    # Summary
    if not check_recoveries_only:
        print(Style.BRIGHT + "\n📊 Summary:")
        print(Fore.GREEN + f"  ✔ Created: {len(created)} ({', '.join(created) if created else 'None'})")
        print(Fore.CYAN + f"  🔁 Updated: {len(updated_issues)} ({', '.join(updated_issues) if updated_issues else 'None'})")
    else:
        print(Style.BRIGHT + "\n🩺 Recovery Check Summary:")
        if recovered:
            print(Fore.GREEN + f"  ✔ Recovered: {len(recovered)} ({', '.join(recovered)})")
        else:
            print(Fore.YELLOW + "  ❕ No recoveries were found.")

    issue_url = f"https://github.com/{GITHUB_OWNER}/{GITHUB_REPO_NAME}/issues?q=is:issue%20state:open%20sort:updated-desc"
    webbrowser.open(issue_url)
    print(Style.RESET_ALL + "Done.")

if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Process dbt Cloud model/test issues via Discovery API")
    parser.add_argument("--test", action="store_true", help="Run in test mode (process only first issue)")
    parser.add_argument("--check-recoveries", action="store_true", help="Only check if open issues have recovered")
    args = parser.parse_args()
    main(test_mode=args.test, check_recoveries_only=args.check_recoveries)
