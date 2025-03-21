#!/usr/bin/env python3

import os
from dotenv import load_dotenv
import re
import requests
from datetime import datetime, timezone, date, timedelta
from colorama import init, Fore, Style
import argparse
import json

# Initialize colorama
init(autoreset=True)

# -----------------------------------------------------------------------------
# Environment Variable Checks
# -----------------------------------------------------------------------------
load_dotenv()
DBT_CLOUD_API_TOKEN = os.getenv("DBT_CLOUD_API_TOKEN")
DBT_CLOUD_ACCOUNT_ID = os.getenv("DBT_CLOUD_ACCOUNT_ID")
GITHUB_API_TOKEN = os.getenv("GITHUB_API_TOKEN")
GITHUB_REPO = 'graniterock/dbt_cloud'

DBT_JOB_IDS = [7911, 724792, 771791, 7932
            #    , 801733, 801705
               ]  # Example only
TEST_MODE = True

if not DBT_CLOUD_API_TOKEN:
    raise ValueError("DBT_CLOUD_API_TOKEN is not set.")
if not DBT_CLOUD_ACCOUNT_ID:
    raise ValueError("DBT_CLOUD_ACCOUNT_ID is not set.")
if not GITHUB_API_TOKEN:
    raise ValueError("GITHUB_API_TOKEN is not set.")
if "/" not in GITHUB_REPO:
    raise ValueError("GITHUB_REPO must be in 'owner/repo' format.")

GITHUB_OWNER, GITHUB_REPO_NAME = GITHUB_REPO.split("/", 1)

DBT_CLOUD_API_BASE = "https://cloud.getdbt.com/api/v2"
DBT_HEADERS = {
    "Content-Type": "application/json",
    "Authorization": f"Bearer {DBT_CLOUD_API_TOKEN}"
}
GITHUB_HEADERS = {
    "Accept": "application/vnd.github+json",
    "Authorization": f"Bearer {GITHUB_API_TOKEN}"
}

# -----------------------------------------------------------------------------
# Tracking File
# -----------------------------------------------------------------------------
TRACKING_FILE = ".dbt_issues_tracker.json"

def load_run_tracker():
    """Load entire tracker JSON, which may hold last processed run_ids AND cached job info."""
    if os.path.exists(TRACKING_FILE):
        with open(TRACKING_FILE, "r") as f:
            return json.load(f)
    else:
        return {
            "last_processed_run_id": {},
            "jobs": {}  # We'll store job metadata in "jobs" by job_id
        }

def save_run_tracker(data):
    with open(TRACKING_FILE, "w") as f:
        json.dump(data, f, indent=2)

# -----------------------------------------------------------------------------
# Caching Job Info
# -----------------------------------------------------------------------------
def fetch_or_cache_job_info(job_id, tracker_data):
    """
    Returns (job_name, project_id, project_name) for job_id, 
    caching results in tracker_data['jobs'] and only refreshing if older than 7 days.
    """
    now_utc = datetime.utcnow()
    jobs_cache = tracker_data.setdefault("jobs", {})
    job_key = str(job_id)
    
    cached_job = jobs_cache.get(job_key)
    refresh_needed = True

    if cached_job:
        last_fetched_str = cached_job.get("last_fetched")
        if last_fetched_str:
            try:
                last_fetched_dt = datetime.fromisoformat(last_fetched_str)
                if (now_utc - last_fetched_dt) < timedelta(days=7):
                    # Use cached if under 7 days old
                    refresh_needed = False
            except:
                pass

    if not refresh_needed:
        return (
            cached_job["job_name"],
            cached_job["project_id"],
            cached_job["project_name"]
        )

    # Otherwise, fetch fresh from dbt Cloud
    job_details = get_job_details(job_id)
    job_name = job_details.get("name", f"Job {job_id}")
    project_id = job_details.get("project_id")
    if project_id:
        project_data = get_project_details(project_id)
        project_name = project_data.get("name", f"Project {project_id}")
    else:
        project_name = "Unknown Project"

    # Store in tracker
    jobs_cache[job_key] = {
        "job_name": job_name,
        "project_id": project_id,
        "project_name": project_name,
        "last_fetched": now_utc.isoformat()
    }
    return job_name, project_id, project_name


# -----------------------------------------------------------------------------
# dbt Cloud API Calls
# -----------------------------------------------------------------------------
def get_job_details(job_id):
    url = f"{DBT_CLOUD_API_BASE}/accounts/{DBT_CLOUD_ACCOUNT_ID}/jobs/{job_id}"
    resp = requests.get(url, headers=DBT_HEADERS)
    resp.raise_for_status()
    data = resp.json()
    return data.get("data", {}) or {}

def get_project_details(project_id):
    url = f"{DBT_CLOUD_API_BASE}/accounts/{DBT_CLOUD_ACCOUNT_ID}/projects/{project_id}"
    resp = requests.get(url, headers=DBT_HEADERS)
    resp.raise_for_status()
    data = resp.json()
    return data.get("data", {}) or {}

def get_most_recent_run_for_job(job_id):
    url = f"{DBT_CLOUD_API_BASE}/accounts/{DBT_CLOUD_ACCOUNT_ID}/runs/?job_definition_id={job_id}&order_by=-id&limit=1"
    resp = requests.get(url, headers=DBT_HEADERS)
    resp.raise_for_status()
    data = resp.json()
    runs = data.get("data", [])
    if not runs:
        return None
    return runs[0]

def get_run_results(run_id):
    url = f"{DBT_CLOUD_API_BASE}/accounts/{DBT_CLOUD_ACCOUNT_ID}/runs/{run_id}/artifacts/run_results.json"
    resp = requests.get(url, headers=DBT_HEADERS)
    resp.raise_for_status()
    return resp.json()

def get_run_details(run_id):
    url = f"{DBT_CLOUD_API_BASE}/accounts/{DBT_CLOUD_ACCOUNT_ID}/runs/{run_id}"
    resp = requests.get(url, headers=DBT_HEADERS)
    resp.raise_for_status()
    data = resp.json()
    return data.get("data", {}) or {}

def discover_all_production_jobs():
    """If you want to discover all 'production' jobs across all projects (optional)."""
    # Example logic, same as before
    return []

# -----------------------------------------------------------------------------
# GitHub API Calls - Single fetch for open issues, plus other helpers
# -----------------------------------------------------------------------------
def fetch_open_issues():
    """Fetch all open issues from GitHub in a single call, ignoring PRs."""
    url = f"https://api.github.com/repos/{GITHUB_OWNER}/{GITHUB_REPO_NAME}/issues?state=open&per_page=100"
    resp = requests.get(url, headers=GITHUB_HEADERS)
    resp.raise_for_status()
    data = resp.json()
    # Exclude pull requests
    issues = [i for i in data if "pull_request" not in i]
    return issues

def build_open_issues_by_title(open_issues):
    """
    Return a dict: { "title": [issueObj, ...], ... }
    for quick lookups by exact title.
    """
    d = {}
    for issue in open_issues:
        t = issue["title"]
        d.setdefault(t, []).append(issue)
    return d

def fetch_closed_issues():
    """If you want to find previously closed issues in one pass, you can fetch them once."""
    url = f"https://api.github.com/repos/{GITHUB_OWNER}/{GITHUB_REPO_NAME}/issues?state=closed&per_page=100"
    resp = requests.get(url, headers=GITHUB_HEADERS)
    resp.raise_for_status()
    data = resp.json()
    # Exclude pull requests
    return [i for i in data if "pull_request" not in i]

def add_comment_to_issue(issue_number, comment_body):
    url = f"https://api.github.com/repos/{GITHUB_OWNER}/{GITHUB_REPO_NAME}/issues/{issue_number}/comments"
    payload = {"body": comment_body}
    resp = requests.post(url, headers=GITHUB_HEADERS, json=payload)
    resp.raise_for_status()
    return resp.json()

def create_github_issue(title, body, labels=None):
    if labels is None:
        labels = []
    url = f"https://api.github.com/repos/{GITHUB_OWNER}/{GITHUB_REPO_NAME}/issues"
    payload = {
        "title": title,
        "body": body,
        "labels": labels
    }
    resp = requests.post(url, headers=GITHUB_HEADERS, json=payload)
    resp.raise_for_status()
    return resp.json()

def update_issue_labels(issue_number, new_labels):
    url = f"https://api.github.com/repos/{GITHUB_OWNER}/{GITHUB_REPO_NAME}/issues/{issue_number}"
    payload = {"labels": new_labels}
    resp = requests.patch(url, headers=GITHUB_HEADERS, json=payload)
    resp.raise_for_status()
    return resp.json()

def get_issue_labels(issue_number):
    url = f"https://api.github.com/repos/{GITHUB_OWNER}/{GITHUB_REPO_NAME}/issues/{issue_number}"
    resp = requests.get(url, headers=GITHUB_HEADERS)
    resp.raise_for_status()
    issue_data = resp.json()
    labels = [label["name"] for label in issue_data.get("labels", [])]
    return labels

def search_github_issues(title, state):
    """
    Perform a GitHub issue search by `title` and `state` (open or closed).
    Returns a list of issues whose titles exactly match `title`.
    """
    search_url = "https://api.github.com/search/issues"
    # For exact title matches, we do something like this:
    query = f"repo:{GITHUB_OWNER}/{GITHUB_REPO_NAME} is:issue is:{state} in:title {title}"
    params = {"q": query}
    
    resp = requests.get(search_url, headers=GITHUB_HEADERS, params=params)
    resp.raise_for_status()
    data = resp.json()
    
    # Filter down to exact title matches
    items = data.get("items", [])
    issues = [i for i in items if i["title"] == title]
    return issues

def get_issue_comments(issue_number):
    comments = []
    page = 1
    per_page = 100
    while True:
        url = f"https://api.github.com/repos/{GITHUB_OWNER}/{GITHUB_REPO_NAME}/issues/{issue_number}/comments"
        params = {"page": page, "per_page": per_page}
        resp = requests.get(url, headers=GITHUB_HEADERS, params=params)
        resp.raise_for_status()
        data = resp.json()
        if not data:
            break
        comments.extend(data)
        if len(data) < per_page:
            break
        page += 1
    return comments

# -----------------------------------------------------------------------------
# Title Building & Utility
# -----------------------------------------------------------------------------
def extract_models_from_compiled_code(compiled_code):
    pattern = r'(from|join)\s+([^\s;]+)'
    matches = re.findall(pattern, compiled_code or "", flags=re.IGNORECASE)
    models = set()
    for _, ref in matches:
        ref_lower = ref.lower()
        if 'operation' in ref_lower or 'run ' in ref_lower:
            continue
        models.add(ref_lower)
    return list(models)

def build_issue_title_for_result(unique_id, compiled_code):
    model_names = extract_models_from_compiled_code(compiled_code or "")
    if len(model_names) == 1:
        return f"{model_names[0]}"
    else:
        return f"{unique_id} (Multiple Models)"

def format_timestamp(timestamp_str):
    if timestamp_str:
        try:
            dt = datetime.fromisoformat(timestamp_str.replace("Z", "+00:00"))
            return dt.strftime("%Y-%m-%d %H:%M:%S UTC")
        except:
            pass
    return timestamp_str

# -----------------------------------------------------------------------------
# Issue Body/Comments
# -----------------------------------------------------------------------------
def identify_test_type(unique_id):
    if unique_id.startswith("test."):
        parts = unique_id.split(".")
        if len(parts) >= 3:
            return parts[2]
    return "Unknown test type"

def build_initial_issue_body(run_id, execution_time, run_link, error_message, compiled_code,
                             model_names, unique_id, closed_issues, is_continued_error, project_id):
    explorer_links_section = ""
    if unique_id and model_names:
        explorer_links_section += "**Model Explorer Links:**\n"
        if len(model_names) > 1:
            explorer_links_section += (
                f"- [{unique_id}]"
                f"(https://cloud.getdbt.com/explore/{DBT_CLOUD_ACCOUNT_ID}/projects/{project_id}/environments/production/details/{unique_id})\n"
            )
        else:
            single_model = model_names[0]
            explorer_links_section += (
                f"- {single_model}: "
                f"[{unique_id}](https://cloud.getdbt.com/explore/{DBT_CLOUD_ACCOUNT_ID}/projects/{project_id}/environments/production/details/{unique_id})\n"
            )
        explorer_links_section += "\n"

    closed_issues_section = ""
    if closed_issues and len(closed_issues) > 0:
        closed_issues_section += "**Previously Closed Issues with Same Name:**\n"
        for ci in closed_issues:
            closed_issues_section += f"- [#{ci['number']}]({ci['html_url']}): {ci['title']}\n"
        closed_issues_section += "\n"

    continued_error_section = ""
    if is_continued_error:
        continued_error_section = (
            "This is a **continued error**, "
            "indicating that the model has failed before.\n\n"
        )

    test_type_section = ""
    if unique_id and unique_id.startswith("test."):
        test_type = identify_test_type(unique_id)
        test_type_section = f"**Test Type:** {test_type}\n\n"

    body = (
        f"{explorer_links_section}"
        f"{closed_issues_section}"
        f"{continued_error_section}"
        f"{test_type_section}"
        f"**Run ID:** {run_id}\n"
        f"**Executed at:** {execution_time}\n"
        f"**Run Link:** {run_link}\n\n"
        f"**Error Message:**\n```\n{error_message}\n```\n\n"
        f"**Compiled Code:**\n```sql\n{compiled_code}\n```"
    )
    return body

def build_ongoing_failure_comment(run_details):
    if not isinstance(run_details, dict):
        run_details = {}
    job = run_details.get("job", {})
    job_id = job.get("id", "Unknown Job ID")
    job_name = job.get("name", "Unknown Job Name")
    project_id = job.get("project_id", "Unknown Project ID")

    run_id = run_details.get("id", "Unknown Run ID")
    execution_time = format_timestamp(run_details.get("created_at", ""))

    comment = (
        f"**Ongoing Failure**\n\n"
        f"**Run ID:** {run_id}\n"
        f"**Job ID:** {job_id}\n"
        f"**Job Name:** {job_name}\n"
        f"**Project ID:** {project_id}\n"
        f"**Executed at:** {execution_time}\n\n"
        f"Failure continues to occur."
    )
    return comment

def build_success_comment(run_details):
    if not isinstance(run_details, dict):
        run_details = {}
    job = run_details.get("job", {})
    job_id = job.get("id", "Unknown Job ID")
    job_name = job.get("name", "Unknown Job Name")
    project_id = job.get("project_id", "Unknown Project ID")

    run_id = run_details.get("id", "Unknown Run ID")
    execution_time = format_timestamp(run_details.get("created_at", ""))

    comment = (
        f"**Run Successful**\n\n"
        f"**Run ID:** {run_id}\n"
        f"**Job ID:** {job_id}\n"
        f"**Job Name:** {job_name}\n"
        f"**Project ID:** {project_id}\n"
        f"**Executed at:** {execution_time}\n\n"
        f"The model ran successfully this time. Marking as **Recent Successful Run**."
    )
    return comment

def has_comment_today(comments, comment_type):
    today_str = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    for c in comments:
        created_at = c.get("created_at", "")
        try:
            created_date = datetime.fromisoformat(created_at.replace("Z", "+00:00")).strftime("%Y-%m-%d")
        except:
            continue
        if created_date == today_str:
            body = c.get("body", "").lower()
            if comment_type == "success" and "recent successful run" in body:
                return True
            if comment_type == "ongoing_failure" and "failure continues to occur" in body:
                return True
    return False

# -----------------------------------------------------------------------------
# Sorting Issues
# -----------------------------------------------------------------------------
def get_issue_sort_key(issue):
    """
    Sort function that assigns a numeric priority to issues based on labels.
    Lower number = higher priority in the sort.
    """
    label_priority_map = {
        "new run failure": 1,
        "1. now, ongoing run": 2,
        "2. next, ongoing run": 3,
        "3. eventually, ongoing": 4,
        "ignore": 99
    }
    labels_lower = [lbl["name"].lower() for lbl in issue.get("labels", [])]
    priorities = [label_priority_map.get(x, 10) for x in labels_lower]
    return min(priorities) if priorities else 10

# -----------------------------------------------------------------------------
# "Is Issue Created Today?" used for # new
# -----------------------------------------------------------------------------
def is_issue_created_today(issue):
    created_str = issue.get("created_at", "")
    if not created_str:
        return False
    try:
        created_dt = datetime.fromisoformat(created_str.replace("Z", "+00:00"))
        return created_dt.date() == datetime.utcnow().date()
    except:
        return False

# -----------------------------------------------------------------------------
# handle_run(...) - We still do direct calls to GH by title if we haven't refactored
# -----------------------------------------------------------------------------
def handle_run(unique_id, run_id, execution_time, is_failure, error_message, compiled_code, project_id):
    """
    Creates/Updates GitHub issues for failing/passing results, using your logic.
    (We haven't changed it to dictionary lookups—this is your existing approach.)
    """
    model_names = extract_models_from_compiled_code(compiled_code or "")
    if len(model_names) == 1:
        issue_title = f"{model_names[0]}"
    else:
        issue_title = f"{unique_id} (Multiple Models)"

    # Now we do direct calls:
    existing_issues = search_github_issues(issue_title, state="open")

    # If any are labeled "ignore", skip
    for issue in existing_issues:
        labels_lower = [lbl["name"].lower() for lbl in issue.get("labels", [])]
        if "ignore" in labels_lower:
            print(Fore.YELLOW + f"Issue #{issue['number']} for '{issue_title}' has label 'ignore'. Skipping updates.")
            return

    closed_issues = []
    if is_failure and not existing_issues:
        closed_issues = search_github_issues(issue_title, state="closed")

    is_continued_error = (is_failure and len(existing_issues) > 0)

    run_details = get_run_details(run_id)
    run_link = f"https://cloud.getdbt.com/deploy/{DBT_CLOUD_ACCOUNT_ID}/projects/{project_id}/runs/{run_id}"
    exec_time_str = format_timestamp(execution_time)

    if is_failure:
        if existing_issues:
            # Ongoing
            issue = existing_issues[0]
            issue_number = issue["number"]
            comments = get_issue_comments(issue_number)
            if has_comment_today(comments, "ongoing_failure"):
                print(Fore.YELLOW + f"Issue #{issue_number} for '{issue_title}' already updated today. Skipping.")
                return
            comment = build_ongoing_failure_comment(run_details)
            add_comment_to_issue(issue_number, comment)
            current_labels = get_issue_labels(issue_number)

            # remove "Recent Successful Run" or "New Run Failure"
            new_labels = [lbl for lbl in current_labels if lbl not in ("Recent Successful Run", "New Run Failure")]
            if "Ongoing Run Failure" not in new_labels:
                new_labels.append("Ongoing Run Failure")
            update_issue_labels(issue_number, new_labels)
            print(Fore.WHITE + f"Updated existing issue #{issue_number} (Ongoing Run Failure).")
        else:
            # brand new
            body = build_initial_issue_body(
                run_id, exec_time_str, run_link, error_message, compiled_code,
                model_names, unique_id, closed_issues, False, project_id
            )
            new_issue = create_github_issue(issue_title, body, labels=["New Run Failure"])
            issue_number = new_issue["number"]
            print(Fore.RED + f"Created new issue #{issue_number} for '{issue_title}' (New Run Failure).")
    else:
        # success scenario
        if existing_issues:
            issue = existing_issues[0]
            issue_number = issue["number"]
            comments = get_issue_comments(issue_number)
            if has_comment_today(comments, "success"):
                print(Fore.YELLOW + f"Issue #{issue_number} for '{issue_title}' already updated today. Skipping.")
                return
            comment = build_success_comment(run_details)
            add_comment_to_issue(issue_number, comment)
            current_labels = get_issue_labels(issue_number)
            new_labels = [lbl for lbl in current_labels if lbl not in ("New Run Failure", "Ongoing Run Failure")]
            if "Recent Successful Run" not in new_labels:
                new_labels.append("Recent Successful Run")
            update_issue_labels(issue_number, new_labels)
            print(Fore.GREEN + f"Added success run comment to existing issue #{issue_number} for '{issue_title}'.")
        else:
            print(Fore.YELLOW + f"No active issue for '{issue_title}' and run is successful. No issue created.")

# -----------------------------------------------------------------------------
# get_issue_counters_for_run(...) - Could also reduce calls
# -----------------------------------------------------------------------------
def get_issue_counters_for_run(run_id):
    """
    # of new, # of active, # on ice
    We'll still call search_github_issues(...) by title for each failing result.
    If you'd like fewer calls, see the dictionary-based approach from prior suggestions.
    """
    run_results_data = get_run_results(run_id)
    results = run_results_data.get("results", [])
    failing_results = [r for r in results if r.get("status") in ("error","fail","warn")]

    seen_titles = set()
    new_count = 0
    active_count = 0
    ignore_count = 0

    for fr in failing_results:
        unique_id = fr.get("unique_id", "")
        compiled_code = fr.get("compiled_code", "")
        issue_title = build_issue_title_for_result(unique_id, compiled_code)
        if issue_title in seen_titles:
            continue
        seen_titles.add(issue_title)

        open_issues = search_github_issues(issue_title, "open")
        if not open_issues:
            continue

        issue = open_issues[0]
        labels_lower = [lbl["name"].lower() for lbl in issue.get("labels", [])]
        if "ignore" in labels_lower:
            ignore_count += 1
        elif is_issue_created_today(issue):
            new_count += 1
        else:
            active_count += 1

    return new_count, active_count, ignore_count

# -----------------------------------------------------------------------------
# generate_summary(...) - now uses the cached job info from tracker
# -----------------------------------------------------------------------------
def generate_summary(jobs_to_process, tracker_data):
    """
    Builds two tables:

    1) "DBT Job Error Summary":
       - # New > 0 => bright red (urgent)
       - elif # Active > 0 => bright blue
       - else => no color
    2) "Open GitHub Issues":
       - "New Run Failure" => bright red
       - "Ongoing Run Failure" => bright blue
       - "ignore" => white
       - else => no color
    """

    # ------------------------------------------------------------------------
    # 1) DBT JOB ERROR SUMMARY
    # ------------------------------------------------------------------------
    summary_rows = []
    for job_id in jobs_to_process:
        job_name, project_id, project_name = fetch_or_cache_job_info(job_id, tracker_data)
        run = get_most_recent_run_for_job(job_id)
        if not run:
            summary_rows.append({
                "project": project_name,
                "job": job_name,
                "run_id": "None",
                "new": "0",
                "active": "0",
                "on_ice": "0"
            })
            continue

        run_id = str(run["id"])
        new_count, active_count, on_ice_count = get_issue_counters_for_run(run_id)
        summary_rows.append({
            "project": project_name,
            "job": job_name,
            "run_id": run_id,
            "new": str(new_count),
            "active": str(active_count),
            "on_ice": str(on_ice_count),
        })

    # Compute dynamic column widths
    if summary_rows:
        max_project_len = max(len(r["project"]) for r in summary_rows)
        max_job_len     = max(len(r["job"])     for r in summary_rows)
        max_runid_len   = max(len(r["run_id"])  for r in summary_rows)
        max_new_len     = max(len(r["new"])     for r in summary_rows)
        max_active_len  = max(len(r["active"])  for r in summary_rows)
        max_ice_len     = max(len(r["on_ice"])  for r in summary_rows)
    else:
        max_project_len = len("Project Name")
        max_job_len     = len("Job Name")
        max_runid_len   = len("Run ID")
        max_new_len     = len("# New")
        max_active_len  = len("# Active")
        max_ice_len     = len("# On Ice")

    # Make sure header text fits
    max_project_len = max(max_project_len, len("Project Name"))
    max_job_len     = max(max_job_len,     len("Job Name"))
    max_runid_len   = max(max_runid_len,   len("Run ID"))
    max_new_len     = max(max_new_len,     len("# New"))
    max_active_len  = max(max_active_len,  len("# Active"))
    max_ice_len     = max(max_ice_len,     len("# On Ice"))

    lines = []
    lines.append("**DBT Job Error Summary**")
    lines.append("-" * 120)

    header_str = (
        f"| {'Project Name':<{max_project_len}} "
        f"| {'Job Name':<{max_job_len}} "
        f"| {'Run ID':<{max_runid_len}} "
        f"| {'# New':<{max_new_len}} "
        f"| {'# Active':<{max_active_len}} "
        f"| {'# On Ice':<{max_ice_len}} |"
    )
    lines.append(header_str)

    sep_str = (
        "|"
        + "-" * (max_project_len+1)
        + "|"
        + "-" * (max_job_len+1)
        + "|"
        + "-" * (max_runid_len+1)
        + "|"
        + "-" * (max_new_len+1)
        + "|"
        + "-" * (max_active_len+1)
        + "|"
        + "-" * (max_ice_len+1)
        + "|"
    )
    lines.append(sep_str)

    # Entire row color based on # New, # Active
    for row in summary_rows:
        new_int = int(row["new"])
        active_int = int(row["active"])
        # # On Ice can remain uncolored, as requested.

        # If # New > 0 => bright red
        if new_int > 0:
            row_color = Style.BRIGHT + Fore.LIGHTRED_EX
        # elif # Active > 0 => bright blue
        elif active_int > 0:
            row_color = Style.BRIGHT + Fore.LIGHTBLUE_EX
        else:
            row_color = ""

        row_str = (
            f"| {row['project']:<{max_project_len}} "
            f"| {row['job']:<{max_job_len}} "
            f"| {row['run_id']:<{max_runid_len}} "
            f"| {row['new']:<{max_new_len}} "
            f"| {row['active']:<{max_active_len}} "
            f"| {row['on_ice']:<{max_ice_len}} |"
        )

        if row_color:
            row_str = row_color + row_str + Style.RESET_ALL

        lines.append(row_str)

    lines.append("-" * 120)
    lines.append("")

    # ------------------------------------------------------------------------
    # 2) OPEN GITHUB ISSUES TABLE
    # ------------------------------------------------------------------------
    lines.append("**Open GitHub Issues**")
    open_issues = fetch_open_issues()  # Single GH API call
    open_issues.sort(key=get_issue_sort_key)

    # Build rows
    issues_rows = []
    for issue in open_issues:
        if "pull_request" in issue:
            continue
        title = issue.get("title","")
        link  = issue.get("html_url","")
        assignees = issue.get("assignees",[])
        assignee_str = ", ".join(a["login"] for a in assignees) if assignees else "None"
        labels_str = ", ".join(lbl["name"] for lbl in issue.get("labels",[]))

        issues_rows.append({
            "issue": issue,
            "title": title,
            "link": link,
            "assignee": assignee_str,
            "labels": labels_str
        })

    if issues_rows:
        max_title_len    = max(len(r["title"])    for r in issues_rows)
        max_link_len     = max(len(r["link"])     for r in issues_rows)
        max_assignee_len = max(len(r["assignee"]) for r in issues_rows)
        max_labels_len   = max(len(r["labels"])   for r in issues_rows)
    else:
        max_title_len    = len("Issue Title")
        max_link_len     = len("Link")
        max_assignee_len = len("Assignee")
        max_labels_len   = len("Labels")

    max_title_len    = max(max_title_len,    len("Issue Title"))
    max_link_len     = max(max_link_len,     len("Link"))
    max_assignee_len = max(max_assignee_len, len("Assignee"))
    max_labels_len   = max(max_labels_len,   len("Labels"))

    lines.append("-" * 120)
    issues_header = (
        f"| {'Issue Title':<{max_title_len}} "
        f"| {'Link':<{max_link_len}} "
        f"| {'Assignee':<{max_assignee_len}} "
        f"| {'Labels':<{max_labels_len}} |"
    )
    lines.append(issues_header)

    issues_sep = (
        "|"
        + "-"*(max_title_len+1)
        + "|"
        + "-"*(max_link_len+1)
        + "|"
        + "-"*(max_assignee_len+1)
        + "|"
        + "-"*(max_labels_len+1)
        + "|"
    )
    lines.append(issues_sep)

    # Decide entire row color by label presence
    for row in issues_rows:
        issue_obj = row["issue"]
        labels_lower = [lbl["name"].lower() for lbl in issue_obj.get("labels", [])]

        if "new run failure" in labels_lower:
            # bright red
            row_color = Style.BRIGHT + Fore.LIGHTRED_EX
        elif "ongoing run failure" in labels_lower:
            # bright blue
            row_color = Style.BRIGHT + Fore.LIGHTBLUE_EX
        elif "ignore" in labels_lower:
            # entire row white
            row_color = Fore.WHITE
        else:
            row_color = ""

        row_str = (
            f"| {row['title']:<{max_title_len}} "
            f"| {row['link']:<{max_link_len}} "
            f"| {row['assignee']:<{max_assignee_len}} "
            f"| {row['labels']:<{max_labels_len}} |"
        )
        if row_color:
            row_str = row_color + row_str + Style.RESET_ALL

        lines.append(row_str)

    lines.append("-" * 120)
    lines.append("")
    lines.append(f"For more details or to open new issues, visit:\n<https://github.com/{GITHUB_OWNER}/{GITHUB_REPO_NAME}/issues>")

    return "\n".join(lines)


# -----------------------------------------------------------------------------
# MAIN
# -----------------------------------------------------------------------------
def main(full_refresh=False, all_production_jobs=False):
    tracker_data = load_run_tracker()
    last_processed_runs = tracker_data["last_processed_run_id"]

    # Decide which jobs to process
    if all_production_jobs:
        print(Fore.BLUE + "Auto-discovering all production jobs...")
        jobs_to_process = discover_all_production_jobs()
    else:
        jobs_to_process = DBT_JOB_IDS
    
    if not jobs_to_process:
        print(Fore.CYAN + "No jobs to process.")
        return

    mode_str = "Full Refresh" if full_refresh else "Normal"
    print(Fore.BLUE + f"Jobs to process ({mode_str}): {jobs_to_process}")

    # For each job
    for job_id in jobs_to_process:
        # fetch (or cache) job info to ensure we have it in tracker
        job_name, project_id, project_name = fetch_or_cache_job_info(job_id, tracker_data)

        print(Fore.MAGENTA + f"Processing Job ID {job_id} ({job_name}) ...")

        if not project_id:
            print(Fore.MAGENTA + f"No valid project_id for job {job_id}. Skipping.")
            continue

        # get most recent run
        run = get_most_recent_run_for_job(job_id)
        if not run:
            print(Fore.MAGENTA + f"No runs found for Job ID {job_id}.")
            continue

        run_id = run["id"]
        if not full_refresh and last_processed_runs.get(str(job_id)) == run_id:
            print(Fore.YELLOW + "Latest job run already processed. Skipping.")
            continue

        execution_time = run.get("created_at","")
        run_results_data = get_run_results(run_id)
        results = run_results_data.get("results", [])
        failing = [r for r in results if r.get("status") in ("error","fail","warn")]

        if len(failing) > 1:
            if TEST_MODE:
                # handle only first
                first_fail = failing[0]
                err_msg = first_fail.get("error") or first_fail.get("message") or "No error message."
                handle_run(
                    first_fail.get("unique_id",""),
                    run_id,
                    execution_time,
                    True,
                    err_msg,
                    first_fail.get("compiled_code",""),
                    project_id
                )
            else:
                # handle all
                for fr in failing:
                    err_msg = fr.get("error") or fr.get("message") or "No error message."
                    handle_run(
                        fr.get("unique_id",""),
                        run_id,
                        execution_time,
                        True,
                        err_msg,
                        fr.get("compiled_code",""),
                        project_id
                    )
        elif len(failing) == 1:
            single_fail = failing[0]
            err_msg = single_fail.get("error") or single_fail.get("message") or "No error message."
            handle_run(
                single_fail.get("unique_id",""),
                run_id,
                execution_time,
                True,
                err_msg,
                single_fail.get("compiled_code",""),
                project_id
            )
        else:
            # success => check each model for success if there's an open issue
            for r in results:
                s = r.get("status")
                uid = r.get("unique_id","")
                cc = r.get("compiled_code","")
                em = r.get("error") or r.get("message") or "No error message."
                if s in ("error","fail","warn"):
                    handle_run(uid, run_id, execution_time, True, em, cc, project_id)
                elif s == "success":
                    handle_run(uid, run_id, execution_time, False, None, cc, project_id)

        # Mark in tracker
        if not full_refresh:
            last_processed_runs[str(job_id)] = run_id

    # save updated tracker (including any job info or last runs)
    save_run_tracker(tracker_data)

    # Finally, produce summary
    summary_str = generate_summary(jobs_to_process, tracker_data)
    print("\n" + summary_str)
    print(Style.RESET_ALL + "Process complete.")

# -----------------------------------------------------------------------------
# CLI
# -----------------------------------------------------------------------------
if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Script to manage dbt Cloud job runs and GitHub issues.")
    parser.add_argument(
        "--full_refresh", action="store_true",
        help="Ignore the run tracker and reprocess all jobs and runs."
    )
    parser.add_argument(
        "--all-production-jobs", action="store_true",
        help="Auto-discover all jobs tied to production environments (ignores DBT_JOB_IDS)."
    )
    args = parser.parse_args()

    main(full_refresh=args.full_refresh, all_production_jobs=args.all_production_jobs)

