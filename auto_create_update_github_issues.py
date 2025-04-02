#!/usr/bin/env python3
import os
import requests
import json
from collections import defaultdict
from dotenv import load_dotenv
from colorama import init, Fore
import argparse
import webbrowser
from datetime import datetime, timezone

# --- Setup ---
load_dotenv()
DBT_CLOUD_API_TOKEN = os.getenv("DBT_CLOUD_API_TOKEN")
DBT_CLOUD_ACCOUNT_ID = os.getenv("DBT_CLOUD_ACCOUNT_ID")
GITHUB_API_TOKEN = os.getenv("GITHUB_API_TOKEN")
GITHUB_REPO = os.getenv("GITHUB_REPO", "graniterock/dbt_cloud")

ENVIRONMENT_PROJECT_MAP = {
    308928: 364989,
}
ENVIRONMENT_IDS = list(ENVIRONMENT_PROJECT_MAP.keys())
GITHUB_OWNER, GITHUB_REPO_NAME = GITHUB_REPO.split("/")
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

def get_latest_comment(issue):
    if issue["comments"] == 0:
        return ""
    response = requests.get(issue["comments_url"], headers=GITHUB_HEADERS)
    response.raise_for_status()
    comments = response.json()
    return comments[-1]["body"] if comments else ""

def delete_comment(comment_url):
    response = requests.delete(comment_url, headers=GITHUB_HEADERS)
    if response.status_code == 204:
        print(Fore.MAGENTA + f"Deleted comment: {comment_url}")
    else:
        print(Fore.RED + f"Failed to delete comment: {comment_url} ({response.status_code})")

def cleanup_today_comments(dry_run=False):
    print(Fore.MAGENTA + "🧹 Scanning for today's bot-created comments...")
    open_issues = get_open_issues()
    today = datetime.now(timezone.utc).date()

    for issue in open_issues.values():
        response = requests.get(issue["comments_url"], headers=GITHUB_HEADERS)
        response.raise_for_status()
        comments = response.json()

        for comment in comments:
            created_at = datetime.fromisoformat(comment["created_at"].replace("Z", "+00:00"))
            is_today = created_at.date() == today
            is_bot_comment = "<!-- dbt-discovery-bot -->" in comment["body"]
            if is_today and is_bot_comment:
                if dry_run:
                    print(Fore.YELLOW + f"[Dry Run] Would delete comment: {comment['url']}")
                else:
                    delete_comment(comment["url"])

def create_github_issue(title, body, labels):
    body += "\n\n<!-- dbt-discovery-bot -->"
    url = f"https://api.github.com/repos/{GITHUB_OWNER}/{GITHUB_REPO_NAME}/issues"
    response = requests.post(url, headers=GITHUB_HEADERS, json={"title": title, "body": body, "labels": labels})
    response.raise_for_status()
    print(Fore.RED + f"Issue created: {title}")

def update_github_issue_comment(issue, comment_body):
    comment_body += "\n\n<!-- dbt-discovery-bot -->"
    response = requests.post(issue["comments_url"], headers=GITHUB_HEADERS, json={"body": comment_body})
    response.raise_for_status()
    print(Fore.CYAN + f"Issue updated: {issue['title']}")

def mark_issue_recovered(issue, executed_at, run_url, run_id):
    comment = (
        f"**Recent Successful Run**\n\n"
        f"Run ID: {run_id}\n"
        f"Executed at: {executed_at}\n"
        f"Run Link: {run_url}\n"
        f"Model is now running successfully.\n\n"
        f"<!-- dbt-discovery-bot -->"
    )
    requests.post(issue["comments_url"], headers=GITHUB_HEADERS, json={"body": comment})
    requests.patch(f"https://api.github.com/repos/{GITHUB_OWNER}/{GITHUB_REPO_NAME}/issues/{issue['number']}",
                   headers=GITHUB_HEADERS, json={"labels": ["Recent Successful Run"]})
    print(Fore.GREEN + f"Issue marked recovered: {issue['title']}")

def get_run_url(account_id, project_id, run_id):
    return f"https://cloud.getdbt.com/deploy/{account_id}/projects/{project_id}/runs/{run_id}/" if run_id else ""

def get_explore_url(account_id, project_id, unique_id):
    return f"https://cloud.getdbt.com/explore/{account_id}/projects/{project_id}/environments/production/details/{unique_id}"

def main(test_mode=False, check_recoveries_only=False, dry_run=False):
    all_models = {}
    failing_tests_by_model = defaultdict(list)
    open_issues = get_open_issues()

    for env_id in ENVIRONMENT_IDS:
        project_id = ENVIRONMENT_PROJECT_MAP[env_id]
        model_edges, test_edges = fetch_state(env_id)

        for edge in model_edges:
            node = edge["node"]
            all_models[node["name"]] = {
                "status": node["executionInfo"]["lastRunStatus"],
                "executed_at": node["executionInfo"]["executeCompletedAt"],
                "error": node["executionInfo"]["lastRunError"] or "No error message",
                "run_url": get_run_url(DBT_CLOUD_ACCOUNT_ID, project_id, node["executionInfo"]["lastRunId"]),
                "run_id": node["executionInfo"]["lastRunId"],
                "unique_id": node["uniqueId"]
            }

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
                            "run_id": node["executionInfo"]["lastRunId"],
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
        run_id = model_data["run_id"]

        if check_recoveries_only:
            if issue:
                latest_comment = get_latest_comment(issue)
                if not is_failing and not has_failing_tests:
                    if f"Run ID: {run_id}" not in latest_comment:
                        if dry_run:
                            print(Fore.YELLOW + f"[Dry Run] Would mark issue recovered: {title}")
                        else:
                            mark_issue_recovered(issue, model_data["executed_at"], model_data["run_url"], run_id)
                    else:
                        print(Fore.YELLOW + f"Issue already marked recovered: {title}")
            continue

        if is_failing or has_failing_tests:
            body_lines = [
                f"**Model Status:** {model_data['status']}",
                f"Run ID: {run_id}",
                f"Executed At: {model_data['executed_at']}",
                f"Run Link: {model_data['run_url']}",
                f"Explore Link: {get_explore_url(DBT_CLOUD_ACCOUNT_ID, project_id, model_data['unique_id'])}",
                f"```
{model_data['error']}
```"
            ]

            if has_failing_tests:
                body_lines.append(f"\n**{len(failing_tests_by_model[model_name])} Failing Test(s):**")
                for test in failing_tests_by_model[model_name]:
                    body_lines.append(
                        f"### {test['name']} ({test['status']})\n"
                        f"- Run ID: {test['run_id']}\n"
                        f"- Executed At: {test['executed_at']}\n"
                        f"- Run Link: {test['run_url']}\n"
                        f"- Explore Link: {get_explore_url(DBT_CLOUD_ACCOUNT_ID, project_id, test['unique_id'])}\n"
                        f"- Column: {test['column']}\n"
                        f"```
{test['error']}
```"
                    )

            full_body = "\n\n".join(body_lines)
            labels = []
            if is_failing:
                labels.append("Model Failure")
            if has_failing_tests:
                labels.append("Test Failure")

            if not issue:
                if dry_run:
                    print(Fore.YELLOW + f"[Dry Run] Would create issue: {title}")
                    print(full_body)
                else:
                    create_github_issue(title, full_body, labels)
            else:
                latest_comment = get_latest_comment(issue)
                if f"Run ID: {run_id}" not in latest_comment:
                    if dry_run:
                        print(Fore.YELLOW + f"[Dry Run] Would update issue: {title}")
                        print(full_body)
                    else:
                        update_github_issue_comment(issue, full_body)
                else:
                    print(Fore.YELLOW + f"Issue unchanged (same run): {title}")

        elif issue and not is_failing and not has_failing_tests:
            latest_comment = get_latest_comment(issue)
            if f"Run ID: {run_id}" not in latest_comment:
                if dry_run:
                    print(Fore.YELLOW + f"[Dry Run] Would mark issue recovered: {title}")
                else:
                    mark_issue_recovered(issue, model_data["executed_at"], model_data["run_url"], run_id)
            else:
                print(Fore.YELLOW + f"Issue already marked recovered: {title}")

    print(Fore.WHITE + "\n✅ Done. Opening GitHub issues page...")
    webbrowser.open(f"https://github.com/{GITHUB_OWNER}/{GITHUB_REPO_NAME}/issues?q=is:issue%20state:open%20sort:created-desc,updated-desc%20-label:ignore,%223.%20Eventually%22")

if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Process dbt Cloud model and test issues via Discovery API")
    parser.add_argument("--test", action="store_true", help="Run in test mode (process only first issue)")
    parser.add_argument("--check-recoveries", action="store_true", help="Only check if open issues have recovered")
    parser.add_argument("--cleanup-today-comments", action="store_true", help="Delete today's comments created by this script")
    parser.add_argument("--dry-run", action="store_true", help="Simulate actions without making any changes")
    args = parser.parse_args()

    if args.cleanup_today_comments:
        cleanup_today_comments(dry_run=args.dry_run)
        exit(0)

    main(test_mode=args.test, check_recoveries_only=args.check_recoveries, dry_run=args.dry_run)