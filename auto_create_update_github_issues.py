#!/usr/bin/env python3
import os
import requests
import json
import csv
from collections import defaultdict
from dotenv import load_dotenv
from colorama import init, Fore
import argparse
import webbrowser
from datetime import datetime, timezone
import logging
from pathlib import Path

log_dir = Path("logs")
log_dir.mkdir(exist_ok=True)
log_file = log_dir / f"dbt_errors_to_issues_{datetime.now().strftime('%Y-%m-%d')}.log"

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    handlers=[
        logging.FileHandler(log_file, encoding="utf-8"),
        logging.StreamHandler()  # This keeps printing to the console
    ]
)
# --- Setup ---
load_dotenv()
DBT_CLOUD_API_TOKEN = os.getenv("DBT_CLOUD_API_TOKEN")
DBT_CLOUD_ACCOUNT_ID = os.getenv("DBT_CLOUD_ACCOUNT_ID")
GITHUB_API_TOKEN = os.getenv("GITHUB_API_TOKEN")
GITHUB_REPO = os.getenv("GITHUB_REPO", "graniterock/dbt_cloud")

# Project configurations
PROJECT_CONFIGS = {
    "dbt_cloud": {
        "environment_id": 12333,
        "project_id": 4991,
        "default_repo": "graniterock/dbt_cloud"
    },
    "roy_kent": {
        "environment_id": 308928,
        "project_id": 364989,
        "default_repo": "graniterock/roy_kent"
    }
}

# Legacy mapping for backward compatibility
ENVIRONMENT_PROJECT_MAP = {
    308928: 364989,
    12333: 4991,
}

# Environment setup based on project selection
def setup_project_config(project_name=None):
    global ENVIRONMENT_IDS, GITHUB_OWNER, GITHUB_REPO_NAME

    if project_name and project_name in PROJECT_CONFIGS:
        # Single project mode
        config = PROJECT_CONFIGS[project_name]
        ENVIRONMENT_IDS = [config["environment_id"]]
        repo = os.getenv("GITHUB_REPO", config["default_repo"])
    else:
        # Multi-project mode (legacy)
        ENVIRONMENT_IDS = list(ENVIRONMENT_PROJECT_MAP.keys())
        repo = os.getenv("GITHUB_REPO", "graniterock/dbt_cloud")

    GITHUB_OWNER, GITHUB_REPO_NAME = repo.split("/")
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

# --- GraphQL Pagination Helpers ---
def fetch_all_models(env_id):
    models_edges = []
    after = None
    first = 500
    query = """
    query ($environmentId: BigInt!, $first: Int!, $after: String) {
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
                  lastSuccessRunId
                  executeCompletedAt
                  lastRunId
                  lastRunError
                }
              }
            }
          }
        }
      }
    }
    """
    while True:
        variables = {"environmentId": env_id, "first": first, "after": after}
        response = requests.post(GRAPHQL_URL, headers=HEADERS, json={"query": query, "variables": variables})
        response.raise_for_status()
        response_json = response.json()
        print(f"DEBUG: API Response: {response_json}")
        if not response_json.get("data") or not response_json["data"].get("environment"):
            print(f"ERROR: Unexpected API response structure. Response: {response_json}")
            raise Exception(f"API returned unexpected structure: {response_json}")
        models_data = response_json["data"]["environment"]["applied"]["models"]
        models_edges.extend(models_data["edges"])
        if models_data["pageInfo"]["hasNextPage"]:
            after = models_data["pageInfo"]["endCursor"]
        else:
            break
    return models_edges

def fetch_all_tests(env_id):
    tests_edges = []
    after = None
    first = 500
    # Original query (without target fallback)
    query = """
    query ($environmentId: BigInt!, $first: Int!, $after: String) {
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
                columnName
                executionInfo {
                  lastRunStatus
                  lastRunError
                  executeCompletedAt
                  executionTime
                  lastRunId
                }
                parents {
                  name
                  resourceType
                }
              }
            }
          }
        }
      }
    }
    """
    while True:
        variables = {"environmentId": env_id, "first": first, "after": after}
        response = requests.post(GRAPHQL_URL, headers=HEADERS, json={"query": query, "variables": variables})
        response.raise_for_status()
        tests_data = response.json()["data"]["environment"]["applied"]["tests"]
        tests_edges.extend(tests_data["edges"])
        if tests_data["pageInfo"]["hasNextPage"]:
            after = tests_data["pageInfo"]["endCursor"]
        else:
            break
    return tests_edges

def fetch_state(env_id):
    models_edges = fetch_all_models(env_id)
    tests_edges = fetch_all_tests(env_id)
    return models_edges, tests_edges

# --- CSV Helper (if needed for backup logging) ---
def write_unlinked_tests_to_csv(unlinked_tests, filename="unlinked_tests.csv"):
    if not unlinked_tests:
        return
    fieldnames = ["test_unique_id", "test_name", "status", "error", "run_id", "executed_at"]
    with open(filename, "w", newline="") as csvfile:
        writer = csv.DictWriter(csvfile, fieldnames=fieldnames)
        writer.writeheader()
        for row in unlinked_tests:
            writer.writerow(row)

# --- GitHub Helpers ---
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
        logging.info("Scanning for today's bot-created comments...")
    else:
        print(Fore.RED + f"Failed to delete comment: {comment_url} ({response.status_code})")
        logging.info(f"Issue created: {title}")

def cleanup_today_comments(dry_run=False):
    print(Fore.MAGENTA + "🪞 Scanning for today's bot-created comments...")
    logging.info("Scanning for today's bot-created comments...")
    open_issues = get_open_issues()
    today = datetime.now(timezone.utc).date()
    for issue in open_issues.values():
        response = requests.get(issue["comments_url"], headers=GITHUB_HEADERS)
        response.raise_for_status()
        comments = response.json()
        for comment in comments:
            created_at = datetime.fromisoformat(comment["created_at"].replace("Z", "+00:00"))
            if created_at.date() == today and "<!-- dbt-discovery-bot -->" in comment["body"]:
                if dry_run:
                    print(Fore.YELLOW + f"[Dry Run] Would delete comment: {comment['url']}")
                else:
                    delete_comment(comment["url"])

def create_github_issue(title, body, labels, claude_metadata=None):
    # Add Claude metadata for sleuthing
    if claude_metadata:
        claude_section = f"""

## Claude Sleuthing Metadata
<!-- claude-metadata:start -->
- **Error Type**: {claude_metadata.get('error_type', 'unknown')}
- **Priority**: {claude_metadata.get('priority', 'medium')}
- **Project**: {claude_metadata.get('project', 'unknown')}
- **Affected Systems**: {claude_metadata.get('affected_systems', 'dbt')}
- **Auto-Sleuth**: {claude_metadata.get('auto_sleuth', 'true')}
<!-- claude-metadata:end -->"""
        body += claude_section

    body += "\n\n<!-- dbt-discovery-bot -->"
    url = f"https://api.github.com/repos/{GITHUB_OWNER}/{GITHUB_REPO_NAME}/issues"
    response = requests.post(url, headers=GITHUB_HEADERS, json={"title": title, "body": body, "labels": labels})
    response.raise_for_status()
    print(Fore.RED + f"Issue created: {title}")
    logging.info(f"Issue created: {title}")

def update_github_issue_comment(issue, comment_body):
    comment_body += "\n\n<!-- dbt-discovery-bot -->"
    response = requests.post(issue["comments_url"], headers=GITHUB_HEADERS, json={"body": comment_body})
    response.raise_for_status()
    print(Fore.CYAN + f"Issue updated: {issue['title']}")
    logging.info(f"Issue updated: {issue['title']}")

def mark_issue_recovered(issue, executed_at, run_url, run_id, explore_link):
    comment = f"""**Recent Successful Run**

Run ID: {run_id}
Executed at: {executed_at}
Run Link: {run_url}
Explore Link: {explore_link}
Model is now running successfully.

<!-- dbt-discovery-bot -->"""
    requests.post(issue["comments_url"], headers=GITHUB_HEADERS, json={"body": comment})
    requests.patch(
        f"https://api.github.com/repos/{GITHUB_OWNER}/{GITHUB_REPO_NAME}/issues/{issue['number']}",
        headers=GITHUB_HEADERS,
        json={"labels": ["Recent Successful Run"]}
    )
    print(Fore.GREEN + f"Issue marked recovered: {issue['title']}")
    logging.info(f"Issue marked recovered: {issue['title']}")

def mark_unlinked_issue_recovered(issue):
    comment = """**This failing unlinked test is now passing.**

No failing test was detected.

<!-- dbt-discovery-bot -->"""
    requests.post(issue["comments_url"], headers=GITHUB_HEADERS, json={"body": comment})
    requests.patch(
        f"https://api.github.com/repos/{GITHUB_OWNER}/{GITHUB_REPO_NAME}/issues/{issue['number']}",
        headers=GITHUB_HEADERS,
        json={"labels": ["Recent Successful Run"]}
    )
    print(Fore.GREEN + f"Issue marked recovered: {issue['title']}")
    logging.info(f"Issue marked recovered: {issue['title']}")

def get_run_url(account_id, project_id, run_id):
    return f"https://cloud.getdbt.com/deploy/{account_id}/projects/{project_id}/runs/{run_id}/" if run_id else ""

def get_explore_url(account_id, project_id, unique_id):
    return f"https://cloud.getdbt.com/explore/{account_id}/projects/{project_id}/environments/production/details/{unique_id}"

def get_claude_metadata(model_data, failing_tests=None, project_name=None):
    """Generate metadata for Claude sleuthing."""
    metadata = {
        "project": project_name or "unknown",
        "affected_systems": "dbt",
        "auto_sleuth": "true"
    }

    # Determine error type and priority
    is_model_failing = model_data["status"] in ["fail", "error", "warn"]
    has_test_failures = failing_tests and len(failing_tests) > 0

    if is_model_failing and has_test_failures:
        metadata["error_type"] = "model_and_test_failure"
        metadata["priority"] = "high"
    elif is_model_failing:
        metadata["error_type"] = "model_failure"
        metadata["priority"] = "high" if model_data["status"] == "error" else "medium"
    elif has_test_failures:
        metadata["error_type"] = "test_failure"
        # Check for critical test types
        critical_tests = [t for t in failing_tests if any(keyword in t["name"].lower()
                         for keyword in ["unique", "not_null", "referential_integrity"])]
        metadata["priority"] = "high" if critical_tests else "medium"
    else:
        metadata["error_type"] = "unknown"
        metadata["priority"] = "low"

    # Determine affected systems based on model name patterns
    model_name = model_data.get("name", "")
    if model_name.startswith("rpt_"):
        metadata["affected_systems"] = "dbt,tableau"
    elif model_name.startswith("dm_"):
        metadata["affected_systems"] = "dbt,snowflake"
    elif model_name.startswith("stg_"):
        metadata["affected_systems"] = "dbt,source_systems"

    return metadata

# --- Main Logic ---
def main(test_mode=False, check_recoveries_only=False, dry_run=False, project_name=None):
    # Setup project configuration
    setup_project_config(project_name)

    all_models = {}
    failing_tests_by_model = defaultdict(list)  # Keys: parent model name
    unlinked_tests = []  # Tests without any parent with resourceType "model"
    open_issues = get_open_issues()

    # Process data for each environment
    for env_id in ENVIRONMENT_IDS:
        project_id = ENVIRONMENT_PROJECT_MAP[env_id]
        model_edges, test_edges = fetch_state(env_id)

        # Process models (keyed by uniqueId and map model name to uniqueId)
        model_names_to_uid = {}
        for edge in model_edges:
            node = edge["node"]
            all_models[node["uniqueId"]] = {
                "name": node["name"],
                "status": node["executionInfo"]["lastRunStatus"],
                "executed_at": node["executionInfo"]["executeCompletedAt"],
                "error": node["executionInfo"].get("lastRunError") or "No error message",
                "run_url": get_run_url(DBT_CLOUD_ACCOUNT_ID, project_id, node["executionInfo"]["lastRunId"]),
                "run_id": node["executionInfo"]["lastRunId"],
                "unique_id": node["uniqueId"],
                "project_id": project_id
            }
            model_names_to_uid[node["name"]] = node["uniqueId"]

        # Process tests and link failing ones by parent's name.
# Process tests and link failing ones by parent's name.
        for edge in test_edges:
            node = edge["node"]
            if node["executionInfo"]["lastRunStatus"] in ["fail", "error", "warn"]:
                model_parents = [p for p in node["parents"] if p["resourceType"] == "model"]
                if model_parents:
                    # Check if any parent model name starts with "rpt_"
                    report_parents = [p for p in model_parents if p["name"].startswith("rpt_")]
                    # If any report models exist, use only them; otherwise, use all model parents.
                    selected_parents = report_parents if report_parents else model_parents

                    for parent in selected_parents:
                        key = parent["name"]
                        failing_tests_by_model[key].append({
                            "name": node["name"],
                            "status": node["executionInfo"]["lastRunStatus"],
                            "error": node["executionInfo"].get("lastRunError") or "No error message",
                            "executed_at": node["executionInfo"]["executeCompletedAt"],
                            "run_url": get_run_url(DBT_CLOUD_ACCOUNT_ID, project_id, node["executionInfo"]["lastRunId"]),
                            "run_id": node["executionInfo"]["lastRunId"],
                            "unique_id": node["uniqueId"]
                        })
                else:
                    unlinked_tests.append({
                        "test_unique_id": node["uniqueId"],
                        "test_name": node["name"],
                        "status": node["executionInfo"]["lastRunStatus"],
                        "error": node["executionInfo"].get("lastRunError") or "No error message",
                        "run_id": node["executionInfo"]["lastRunId"],
                        "executed_at": node["executionInfo"]["executeCompletedAt"],
                        "run_url": get_run_url(DBT_CLOUD_ACCOUNT_ID, project_id, node["executionInfo"]["lastRunId"]),
                        "project_id": project_id
                    })

    # Process each model's GitHub issue
    count = 0
    for model_uid, model_data in all_models.items():
        if test_mode and count >= 1:
            break
        count += 1

        title = model_data["name"]
        issue = open_issues.get(title)
        is_failing = model_data["status"] in ["fail", "error", "warn"]
        has_failing_tests = title in failing_tests_by_model
        run_id = model_data["run_id"]
        explore_link = get_explore_url(DBT_CLOUD_ACCOUNT_ID, model_data["project_id"], model_data["unique_id"])

        if check_recoveries_only:
            if issue:
                latest_comment = get_latest_comment(issue)
                model_status_success = (model_data["status"] == "success")
                test_status_success = not has_failing_tests

                if model_status_success and test_status_success:
                    if f"Run ID: {run_id}" not in latest_comment:
                        if dry_run:
                            print(Fore.YELLOW + f"[Dry Run] Would mark issue recovered: {title}")
                        else:
                            mark_issue_recovered(issue, model_data["executed_at"], model_data["run_url"], run_id, explore_link)
                    else:
                        print(Fore.YELLOW + f"Issue already marked recovered: {title}")
                        logging.info(f"Issue already marked recovered: {title}")
                else:
                    print(Fore.YELLOW + f"Model or related tests still failing: {title}")
                    logging.info(f"Model or related tests still failing: {title}")
            continue

        if is_failing or has_failing_tests:
            if has_failing_tests and model_data["status"] == "success":
                tests_for_model = failing_tests_by_model[title]
                combined_test_errors = "\n\n".join(
                    [f"Test '{test['name']}': {test['error']}" for test in tests_for_model]
                )
                error_message = combined_test_errors if combined_test_errors.strip() else "No error message"
            else:
                error_message = model_data["error"]

            body_lines = [
                f"**Model Status:** {model_data['status']}",
                f"Run ID: {run_id}",
                f"Executed At: {model_data['executed_at']}",
                f"Run Link: {model_data['run_url']}",
                f"Explore Link: {explore_link}",
                f"""```
{error_message}
```"""
            ]

            if has_failing_tests:
                tests_for_model = failing_tests_by_model[title]
                body_lines.append(f"\n**{len(tests_for_model)} Failing Test(s):**")
                for test in tests_for_model:
                    body_lines.append(
                        f"""### {test['name']} ({test['status']})
- Run ID: {test['run_id']}
- Executed At: {test['executed_at']}
- Run Link: {test['run_url']}

{test['error']}"""
                    )

            full_body = "\n\n".join(body_lines)
            labels = []
            if is_failing:
                labels.append("Model Failure")
            if has_failing_tests:
                labels.append("Test Failure")

            # Generate Claude metadata
            tests_for_model = failing_tests_by_model.get(title, []) if has_failing_tests else None
            claude_metadata = get_claude_metadata(model_data, tests_for_model, project_name)

            if not issue:
                if dry_run:
                    print(Fore.YELLOW + f"[Dry Run] Would create issue: {title}")
                    # print(full_body)
                else:
                    create_github_issue(title, full_body, labels, claude_metadata)
            else:
                latest_comment = get_latest_comment(issue)
                if f"Run ID: {run_id}" not in latest_comment:
                    if dry_run:
                        print(Fore.YELLOW + f"[Dry Run] Would update issue: {title}")
                        # print(full_body)
                    else:
                        update_github_issue_comment(issue, full_body)
                else:
                    print(Fore.YELLOW + f"Issue unchanged (same run): {title}")
                    logging.info(f"Issue unchanged (same run): {title}")
        elif issue and not is_failing and not has_failing_tests:
            latest_comment = get_latest_comment(issue)
            model_status_success = (model_data["status"] == "success")
            test_status_success = not has_failing_tests
            if model_status_success and test_status_success:
                if f"Run ID: {run_id}" not in latest_comment:
                    if dry_run:
                        print(Fore.YELLOW + f"[Dry Run] Would mark issue recovered: {title}")
                    else:
                        mark_issue_recovered(issue, model_data["executed_at"], model_data["run_url"], run_id, explore_link)
                else:
                    print(Fore.YELLOW + f"Issue already marked recovered: {title}")
                    logging.info(f"Issue already marked recovered: {title}")
            else:
                print(Fore.YELLOW + f"Model or related tests still failing: {title}")
                logging.info(f"Model or related tests still failing: {title}")

    # Process unlinked tests as separate issues
    current_unlinked_titles = set()
    for test in unlinked_tests:
        issue_title = f"{test['test_name']}"
        current_unlinked_titles.add(issue_title)
        test_explore_link = get_explore_url(DBT_CLOUD_ACCOUNT_ID, test["project_id"], test["test_unique_id"])
        body = f"""**Test Status:** {test['status']}
Run ID: {test['run_id']}
Executed At: {test['executed_at']}
Run Link: {test['run_url']}
Explore Link: {test_explore_link}
{test['error']}
"""
        labels = ["Test Failure"]

        # Generate Claude metadata for unlinked test
        test_metadata = {
            "error_type": "unlinked_test_failure",
            "priority": "medium",
            "project": project_name or "unknown",
            "affected_systems": "dbt",
            "auto_sleuth": "true"
        }

        issue = open_issues.get(issue_title)
        if not issue:
            if dry_run:
                print(Fore.YELLOW + f"[Dry Run] Would create unlinked test issue: {issue_title}")
                # print(body)
            else:
                create_github_issue(issue_title, body, labels, test_metadata)
        else:
            latest_comment = get_latest_comment(issue)
            if f"Run ID: {test['run_id']}" not in latest_comment:
                if dry_run:
                    print(Fore.YELLOW + f"[Dry Run] Would update unlinked test issue: {issue_title}")
                    # print(body)
                else:
                    update_github_issue_comment(issue, body)
            else:
                print(Fore.YELLOW + f"Unlinked test issue unchanged: {issue_title}")
                logging.info(f"Unlinked test issue unchanged: {issue_title}")

    # Mark recovered any unlinked test issues that are no longer failing
    for title, issue in open_issues.items():
        if title.startswith("Unlinked Test:") and title not in current_unlinked_titles:
            if dry_run:
                print(Fore.YELLOW + f"[Dry Run] Would mark unlinked test issue recovered: {title}")
            else:
                mark_unlinked_issue_recovered(issue)

    print(Fore.WHITE + "\n✅ Done. Opening GitHub issues page...")
    if not dry_run:
        webbrowser.open(f"https://github.com/{GITHUB_OWNER}/{GITHUB_REPO_NAME}/issues?q=is%3Aissue%20state%3Aopen%20sort%3Acreated-desc%2Cupdated-desc%20-label%3A%22Waiting%20for%20Production%22")

if __name__ == "__main__":
    logging.info("--------------- Script started at " + datetime.now().strftime("%Y-%m-%d %H:%M:%S") + " ------------")
    parser = argparse.ArgumentParser(description="Process dbt Cloud model and test issues via Discovery API")
    parser.add_argument("--test", action="store_true", help="Run in test mode (process only first issue)")
    parser.add_argument("--check-recoveries", action="store_true", help="Only check if open issues have recovered")
    parser.add_argument("--cleanup-today-comments", action="store_true", help="Delete today's comments created by this script")
    parser.add_argument("--dry-run", action="store_true", help="Simulate actions without making any changes")
    parser.add_argument("--project", choices=["dbt_cloud", "roy_kent"], help="Target specific project (dbt_cloud or roy_kent)")
    args = parser.parse_args()

    if args.cleanup_today_comments:
        cleanup_today_comments(dry_run=args.dry_run)
        exit(0)

    main(test_mode=args.test, check_recoveries_only=args.check_recoveries, dry_run=args.dry_run, project_name=args.project)
    logging.info("--------------- Script finished at " + datetime.now().strftime("%Y-%m-%d %H:%M:%S") + " ------------")
