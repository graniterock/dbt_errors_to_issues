#!/usr/bin/env python3
import os
import requests
import json
from collections import defaultdict
from dotenv import load_dotenv
from colorama import init, Fore
import argparse
import webbrowser

# --- Setup ---
load_dotenv()
DBT_CLOUD_API_TOKEN = os.getenv("DBT_CLOUD_API_TOKEN")
DBT_CLOUD_ACCOUNT_ID = os.getenv("DBT_CLOUD_ACCOUNT_ID")
GITHUB_API_TOKEN = os.getenv("GITHUB_API_TOKEN")
GITHUB_REPO = os.getenv("GITHUB_REPO", "graniterock/dbt_cloud")

ENVIRONMENT_PROJECT_MAP = {
    308928: 364989,
    # 12333: 4991
}
ENVIRONMENT_IDS = list(ENVIRONMENT_PROJECT_MAP.keys())
GITHUB_OWNER, GITHUB_REPO_NAME = GITHUB_REPO.split("/")
TRACKING_FILE = ".dbt_discovery_tracker.json"
HEADERS = {
    "Authorization": f"Bearer {DBT_CLOUD_API_TOKEN}",
    "Content-Type": "application/json"
}
GITHUB_HEADERS = {
    "Accept": "application/vnd.github+json",
    "Authorization": f"Bearer {GITHUB_API_TOKEN}"
}
GRAPHQL_URL = "https://metadata.cloud.getdbt.com/graphql"
init(autoreset=True)

# --- GraphQL Query ---
MODEL_AND_TEST_QUERY = """
query ($environmentId: BigInt!, $first: Int!) {  
  environment(id: $environmentId) {  
    applied {  
      models(first: $first) {  
        edges {  
          node {  
            uniqueId  
            name  
            executionInfo {  
              lastRunStatus  
              lastSuccessRunId  
              executeCompletedAt
              lastRunId
              lastRunError
            }  
          }  
        }  
      }  
      tests(first: $first) {  
        edges {  
          node {  
            uniqueId  
            name  
            columnName  
            parents {  
              name  
              resourceType  
            }  
            executionInfo {  
              lastRunStatus  
              lastRunError  
              executeCompletedAt  
              executionTime  
              lastRunId
            }  
          }  
        }  
      }  
    }  
  }  
}
"""

# --- Helpers ---
def fetch_state(env_id):
    variables = {"environmentId": env_id, "first": 500}
    response = requests.post(GRAPHQL_URL, headers=HEADERS, json={"query": MODEL_AND_TEST_QUERY, "variables": variables})
    response.raise_for_status()
    data = response.json()["data"]["environment"]["applied"]
    return data["models"]["edges"], data["tests"]["edges"]

def get_open_issues():
    url = f"https://api.github.com/repos/{GITHUB_OWNER}/{GITHUB_REPO_NAME}/issues?state=open&per_page=100"
    response = requests.get(url, headers=GITHUB_HEADERS)
    response.raise_for_status()
    return {issue["title"]: issue for issue in response.json()}

def create_github_issue(title, body, labels):
    url = f"https://api.github.com/repos/{GITHUB_OWNER}/{GITHUB_REPO_NAME}/issues"
    response = requests.post(url, headers=GITHUB_HEADERS, json={"title": title, "body": body, "labels": labels})
    response.raise_for_status()
    print(Fore.RED + f"Issue created: {title}")

def update_github_issue_comment(issue, comment_body):
    response = requests.post(issue["comments_url"], headers=GITHUB_HEADERS, json={"body": comment_body})
    response.raise_for_status()
    print(Fore.CYAN + f"Issue updated: {issue['title']}")

def mark_issue_recovered(issue, executed_at, run_url):
    comment = (
        f"**Recent Successful Run**\n\n"
        f"Executed at: {executed_at}\n"
        f"Run Link: {run_url}\n"
        f"Model is now running successfully."
    )
    requests.post(issue["comments_url"], headers=GITHUB_HEADERS, json={"body": comment})
    requests.patch(f"https://api.github.com/repos/{GITHUB_OWNER}/{GITHUB_REPO_NAME}/issues/{issue['number']}",
                   headers=GITHUB_HEADERS, json={"labels": ["Recent Successful Run"]})
    print(Fore.GREEN + f"Issue marked recovered: {issue['title']}")

def get_run_url(account_id, project_id, run_id):
    return f"https://cloud.getdbt.com/deploy/{account_id}/projects/{project_id}/runs/{run_id}/" if run_id else ""

def get_explore_url(account_id, project_id, unique_id):
    return f"https://cloud.getdbt.com/explore/{account_id}/projects/{project_id}/environments/production/details/{unique_id}"

# --- Main ---
def main(test_mode=False, check_recoveries_only=False):
    all_models = {}
    failing_tests_by_model = defaultdict(list)
    open_issues = get_open_issues()

    for env_id in ENVIRONMENT_IDS:
        project_id = ENVIRONMENT_PROJECT_MAP[env_id]
        model_edges, test_edges = fetch_state(env_id)

        # Process models
        for edge in model_edges:
            node = edge["node"]
            all_models[node["name"]] = {
                "status": node["executionInfo"]["lastRunStatus"],
                "executed_at": node["executionInfo"]["executeCompletedAt"],
                "error": node["executionInfo"]["lastRunError"] or "No error message",
                "run_url": get_run_url(DBT_CLOUD_ACCOUNT_ID, project_id, node["executionInfo"]["lastRunId"]),
                "unique_id": node["uniqueId"]
            }

        # Process tests
        for edge in test_edges:
            node = edge["node"]
            if node["executionInfo"]["lastRunStatus"] in ["fail", "error", "warn"]:
                for parent in node["parents"]:
                    if parent["resourceType"] == "model":
                        failing_tests_by_model[parent["name"]].append({
                            "name": node["name"],
                            "status": node["executionInfo"]["lastRunStatus"],
                            "error": node["executionInfo"]["lastRunError"] or "No error message",
                            "executed_at": node["executionInfo"]["executeCompletedAt"],
                            "run_url": get_run_url(DBT_CLOUD_ACCOUNT_ID, project_id, node["executionInfo"]["lastRunId"]),
                            "column": node.get("columnName"),
                            "unique_id": node["uniqueId"]
                        })

    count = 0
    for model_name, model_data in all_models.items():
        if test_mode and count >= 1:
            break
        count += 1

        title = model_name
        issue = open_issues.get(title)
        is_failing = model_data["status"] in ["fail", "error", "warn"]
        has_failing_tests = model_name in failing_tests_by_model

        # ✅ RECOVERY ONLY MODE
        if check_recoveries_only:
            if issue and not is_failing and not has_failing_tests:
                mark_issue_recovered(issue, model_data["executed_at"])
            continue

        # ✅ CREATE/UPDATE MODE
        if is_failing or has_failing_tests:
            body_lines = [
                f"**Model Status:** {model_data['status']}",
                f"**Executed At:** {model_data['executed_at']}",
                f"**Run Link:** {model_data['run_url']}",
                f"**Explore Link:** {get_explore_url(DBT_CLOUD_ACCOUNT_ID, project_id, model_data['unique_id'])}",
                f"```\n{model_data['error']}\n```"
            ]

            if has_failing_tests:
                body_lines.append(f"\n**{len(failing_tests_by_model[model_name])} Failing Test(s):**")
                for test in failing_tests_by_model[model_name]:
                    line = (
                        f"### {test['name']} ({test['status']})\n"
                        f"- Executed At: {test['executed_at']}\n"
                        f"- Run Link: {test['run_url']}\n"
                        f"- Explore Link: {get_explore_url(DBT_CLOUD_ACCOUNT_ID, project_id, test['unique_id'])}\n"
                        f"- Column: {test['column']}\n"
                        f"```\n{test['error']}\n```"
                    )
                    body_lines.append(line)

            full_body = "\n\n".join(body_lines)
            labels = []
            if is_failing:
                labels.append("Model Failure")
            if has_failing_tests:
                labels.append("Test Failure")

            if not issue:
                create_github_issue(title, full_body, labels)
            else:
                update_github_issue_comment(issue, full_body)

        elif issue:
            mark_issue_recovered(issue, model_data["executed_at"])

    print(Fore.WHITE + "\n✅ Done. Opening GitHub issues page...")
    webbrowser.open(f"https://github.com/{GITHUB_OWNER}/{GITHUB_REPO_NAME}/issues?q=is:issue%20state:open%20sort:created-desc,updated-desc%20-label:ignore,%223.%20Eventually%22")

# --- CLI Interface ---
if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Process dbt Cloud model and test issues via Discovery API")
    parser.add_argument("--test", action="store_true", help="Run in test mode (process only first issue)")
    parser.add_argument("--check-recoveries", action="store_true", help="Only check if open issues have recovered")
    args = parser.parse_args()
    main(test_mode=args.test, check_recoveries_only=args.check_recoveries)
