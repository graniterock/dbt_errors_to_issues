#!/usr/bin/env python3

import os
from dotenv import load_dotenv
import re
import requests
from datetime import datetime, timezone
from colorama import init, Fore, Style
import argparse
import json

# Initialize colorama
init(autoreset=True)

# -----------------------------------
# Configuration and Environment Checks
# -----------------------------------
load_dotenv()
DBT_CLOUD_API_TOKEN = os.getenv("DBT_CLOUD_API_TOKEN")
DBT_CLOUD_ACCOUNT_ID = os.getenv("DBT_CLOUD_ACCOUNT_ID")
GITHUB_API_TOKEN = os.getenv("GITHUB_API_TOKEN")
GITHUB_REPO = 'graniterock/dbt_cloud'

# By default, we still have a hardcoded list of job IDs (in case we *don't* use the flag).
DBT_JOB_IDS = [7911, 724792, 131279, 7932, 771791]  # Example only

TEST_MODE = False  # If True, process only the first failing model per run

# Validate environment variables
if not DBT_CLOUD_API_TOKEN:
    raise ValueError("DBT_CLOUD_API_TOKEN is not set. Please set the environment variable.")
if not DBT_CLOUD_ACCOUNT_ID:
    raise ValueError("DBT_CLOUD_ACCOUNT_ID is not set. Please set the environment variable.")
if not GITHUB_API_TOKEN:
    raise ValueError("GITHUB_API_TOKEN is not set. Please set the environment variable.")
if "/" not in GITHUB_REPO:
    raise ValueError("GITHUB_REPO must be in 'owner/repo' format.")

GITHUB_OWNER, GITHUB_REPO_NAME = GITHUB_REPO.split("/", 1)

DBT_CLOUD_API_BASE = "https://cloud.getdbt.com/api/v2"

DBT_HEADERS = {
    "Content-Type": "application/json",
    "Authorization": f"Bearer {DBT_CLOUD_API_TOKEN}",
}
GITHUB_HEADERS = {
    "Accept": "application/vnd.github+json",
    "Authorization": f"Bearer {GITHUB_API_TOKEN}",
}

# -----------------------------------
# Tracking File to Avoid Reprocessing the Same Run
# -----------------------------------
TRACKING_FILE = ".dbt_issues_tracker.json"

def load_run_tracker():
    if os.path.exists(TRACKING_FILE):
        with open(TRACKING_FILE, "r") as f:
            return json.load(f)
    else:
        return {"last_processed_run_id": {}}

def save_run_tracker(data):
    with open(TRACKING_FILE, "w") as f:
        json.dump(data, f)

# -----------------------------------
# Helper Functions (dbt Cloud)
# -----------------------------------
def get_projects():
    """
    Returns a list of project objects. Each object has at least an 'id' and 'name'.
    """
    # Paginate if needed. Here we assume < 100 projects
    url = f"{DBT_CLOUD_API_BASE}/accounts/{DBT_CLOUD_ACCOUNT_ID}/projects/?limit=100"
    resp = requests.get(url, headers=DBT_HEADERS)
    resp.raise_for_status()
    data = resp.json()
    return data.get("data", [])

def get_environments_for_project(project_id):
    """
    Returns a list of environment objects for a given project.
    Each environment object may have fields like 'id', 'name', 'type'.
    """
    url = f"{DBT_CLOUD_API_BASE}/accounts/{DBT_CLOUD_ACCOUNT_ID}/projects/{project_id}/environments"
    resp = requests.get(url, headers=DBT_HEADERS)
    resp.raise_for_status()
    data = resp.json()
    return data.get("data", [])

def get_environment_details(environment_id):
    """
    Fetch a single environment's details. Useful if you need to confirm it's 'production'.
    """
    url = f"{DBT_CLOUD_API_BASE}/accounts/{DBT_CLOUD_ACCOUNT_ID}/environments/{environment_id}"
    resp = requests.get(url, headers=DBT_HEADERS)
    resp.raise_for_status()
    data = resp.json()
    return data.get("data", {})

def get_jobs_for_project(project_id):
    """
    Returns a list of job objects for the specified project.
    """
    # We can paginate similarly if there's a large number of jobs.
    url = f"{DBT_CLOUD_API_BASE}/accounts/{DBT_CLOUD_ACCOUNT_ID}/jobs?project_id={project_id}&limit=100"
    resp = requests.get(url, headers=DBT_HEADERS)
    resp.raise_for_status()
    data = resp.json()
    return data.get("data", [])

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
    run_data = data.get("data", {})
    if not isinstance(run_data, dict):
        run_data = {}
    return run_data

def get_job_details(job_id):
    url = f"{DBT_CLOUD_API_BASE}/accounts/{DBT_CLOUD_ACCOUNT_ID}/jobs/{job_id}"
    resp = requests.get(url, headers=DBT_HEADERS)
    resp.raise_for_status()
    data = resp.json()
    job_data = data.get("data", {})
    if not isinstance(job_data, dict):
        job_data = {}
    return job_data

def get_project_details(project_id):
    url = f"{DBT_CLOUD_API_BASE}/accounts/{DBT_CLOUD_ACCOUNT_ID}/projects/{project_id}"
    resp = requests.get(url, headers=DBT_HEADERS)
    resp.raise_for_status()
    data = resp.json()
    project_data = data.get("data", {})
    return project_data

# -----------------------------------
# Helper Functions (GitHub)
# -----------------------------------
def search_github_issues(title, state):
    search_url = "https://api.github.com/search/issues"
    query = f"repo:{GITHUB_OWNER}/{GITHUB_REPO_NAME} is:issue is:{state} in:title {title}"
    params = {"q": query}
    resp = requests.get(search_url, headers=GITHUB_HEADERS, params=params)
    resp.raise_for_status()
    data = resp.json()
    issues = [i for i in data.get("items", []) if i["title"] == title]
    return issues

def get_open_github_issues_by_title(title):
    return search_github_issues(title, state="open")

def get_closed_github_issues_by_title(title):
    return search_github_issues(title, state="closed")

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

def add_comment_to_issue(issue_number, comment_body):
    url = f"https://api.github.com/repos/{GITHUB_OWNER}/{GITHUB_REPO_NAME}/issues/{issue_number}/comments"
    payload = {"body": comment_body}
    resp = requests.post(url, headers=GITHUB_HEADERS, json=payload)
    resp.raise_for_status()
    return resp.json()

def get_issue_labels(issue_number):
    url = f"https://api.github.com/repos/{GITHUB_OWNER}/{GITHUB_REPO_NAME}/issues/{issue_number}"
    resp = requests.get(url, headers=GITHUB_HEADERS)
    resp.raise_for_status()
    issue_data = resp.json()
    labels = [label["name"] for label in issue_data.get("labels", [])]
    return labels

def update_issue_labels(issue_number, new_labels):
    url = f"https://api.github.com/repos/{GITHUB_OWNER}/{GITHUB_REPO_NAME}/issues/{issue_number}"
    payload = {"labels": new_labels}
    resp = requests.patch(url, headers=GITHUB_HEADERS, json=payload)
    resp.raise_for_status()
    return resp.json()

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

# -----------------------------------
# Discovery of All Production Jobs
# -----------------------------------
def discover_all_production_jobs():
    """
    Returns a list of job IDs for every job in each project that is tied to a 'production' environment.
    This function:
      - fetches all projects
      - fetches all jobs in each project
      - filters out any job whose associated environment is not production
    Adjust the filtering logic to match your environment naming or environment type checks.
    """
    all_prod_job_ids = []
    projects = get_projects()
    
    for project in projects:
        project_id = project.get("id")
        if not project_id:
            continue
        
        # Get all jobs for this project
        jobs = get_jobs_for_project(project_id)
        
        for job in jobs:
            environment_id = job.get("environment_id")
            if not environment_id:
                continue
            
            # Check environment details to see if it is production
            env_details = get_environment_details(environment_id)
            
            # Adjust condition depending on how your dbt environment indicates "production"
            if env_details.get("type") == "production":
                # or check if env_details["name"] == "Production"
                all_prod_job_ids.append(job["id"])
    
    return all_prod_job_ids

# -----------------------------------
# Utility: Time & Code Extraction
# -----------------------------------
def format_timestamp(timestamp_str):
    if timestamp_str:
        try:
            exec_dt = datetime.fromisoformat(timestamp_str.replace("Z", "+00:00"))
            return exec_dt.strftime("%Y-%m-%d %H:%M:%S UTC")
        except:
            pass
    return timestamp_str

def extract_models_from_compiled_code(compiled_code):
    """
    Looks for references after FROM or JOIN in the code and returns them as potential model names.
    """
    pattern = r'(from|join)\s+([^\s;]+)'
    matches = re.findall(pattern, compiled_code, flags=re.IGNORECASE)
    models = set()
    for _, ref in matches:
        ref_lower = ref.lower()
        if 'operation' in ref_lower or 'run ' in ref_lower:
            continue
        models.add(ref_lower)
    return list(models)

# -----------------------------------
# Issue Body and Comments
# -----------------------------------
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

    job = run_details.get("job")
    if not isinstance(job, dict) or job is None:
        # Fallback to fetch job details
        job_id = run_details.get("job_id")
        if job_id:
            job = get_job_details(job_id)
        else:
            job = {}

    job_id = job.get("id", "Unknown Job ID")
    job_name = job.get("name", "Unknown Job Name")
    project_id = job.get("project_id", "Unknown Project ID")

    run_id = run_details.get("id", "Unknown Run ID")
    execution_time = run_details.get("created_at", "")
    execution_time = format_timestamp(execution_time)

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

    job = run_details.get("job")
    if not isinstance(job, dict) or job is None:
        job_id = run_details.get("job_id")
        if job_id:
            job = get_job_details(job_id)
        else:
            job = {}

    job_id = job.get("id", "Unknown Job ID")
    job_name = job.get("name", "Unknown Job Name")
    project_id = job.get("project_id", "Unknown Project ID")

    run_id = run_details.get("id", "Unknown Run ID")
    execution_time = run_details.get("created_at", "")
    execution_time = format_timestamp(execution_time)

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
    for comment in comments:
        created_at = comment.get("created_at", "")
        try:
            created_date = datetime.fromisoformat(created_at.replace("Z", "+00:00")).strftime("%Y-%m-%d")
        except:
            continue
        
        if created_date == today_str:
            body = comment.get("body", "").lower()
            if comment_type == "success" and "recent successful run" in body:
                return True
            if comment_type == "ongoing_failure" and "failure continues to occur" in body:
                return True
    return False

# -----------------------------------
# Issue Handling
# -----------------------------------
def handle_run(unique_id, run_id, execution_time, is_failure, error_message, compiled_code, project_id):
    model_names = extract_models_from_compiled_code(compiled_code or "")

    if len(model_names) == 1:
        issue_title = f"{model_names[0]}"
    else:
        issue_title = f"{unique_id} (Multiple Models)"

    # Fetch all open issues for this exact title
    existing_issues = get_open_github_issues_by_title(issue_title)

    # 1) Check if any of these issues has label "ignore"
    #    If so, we skip *all* updates/creation.
    for issue in existing_issues:
        labels_lower = [lbl["name"].lower() for lbl in issue.get("labels", [])]
        if "ignore" in labels_lower:
            print(Fore.YELLOW + f"Issue #{issue['number']} for '{issue_title}' has label 'ignore'. Skipping updates.")
            return  # ← Skip all further processing for this model

    # 2) If we get here, it means none of the existing issues is labeled "ignore."
    #    Proceed with normal logic.

    closed_issues = []
    if is_failure and not existing_issues:
        closed_issues = get_closed_github_issues_by_title(issue_title)

    is_continued_error = (is_failure and len(existing_issues) > 0)

    run_details = get_run_details(run_id)
    run_link = f"https://cloud.getdbt.com/deploy/{DBT_CLOUD_ACCOUNT_ID}/projects/{project_id}/runs/{run_id}"
    execution_time_str = format_timestamp(execution_time)

    if is_failure:
        if existing_issues:
            # Ongoing run failure
            issue_number = existing_issues[0]["number"]
            comments = get_issue_comments(issue_number)
            if has_comment_today(comments, "ongoing_failure"):
                print(Fore.YELLOW + f"Issue #{issue_number} for '{issue_title}' already updated today. Skipping.")
                return

            comment = build_ongoing_failure_comment(run_details)
            add_comment_to_issue(issue_number, comment)
            current_labels = get_issue_labels(issue_number)

            # Remove success label if present
            new_labels = [lbl for lbl in current_labels if lbl != "Recent Successful Run"]
            # Ensure "Ongoing Run Failure" is present
            if "Ongoing Run Failure" not in new_labels:
                new_labels.append("Ongoing Run Failure")
            # Remove "New Run Failure" if present
            new_labels = [lbl for lbl in new_labels if lbl != "New Run Failure"]
            update_issue_labels(issue_number, new_labels)

            print(Fore.WHITE + f"Updated existing issue #{issue_number} for '{issue_title}' (Ongoing Run Failure).")
        else:
            # New run failure
            body = build_initial_issue_body(
                run_id, execution_time_str, run_link,
                error_message, compiled_code, model_names,
                unique_id, closed_issues, is_continued_error=False,
                project_id=project_id
            )
            new_issue = create_github_issue(
                issue_title, 
                body,
                labels=["New Run Failure"]
            )
            issue_number = new_issue["number"]
            print(Fore.RED + f"Created new issue #{issue_number} for '{issue_title}' (New Run Failure).")
    else:
        # Success scenario
        if existing_issues:
            issue_number = existing_issues[0]["number"]
            comments = get_issue_comments(issue_number)
            if has_comment_today(comments, "success"):
                print(Fore.YELLOW + f"Issue #{issue_number} for '{issue_title}' already updated today. Skipping.")
                return

            comment = build_success_comment(run_details)
            add_comment_to_issue(issue_number, comment)

            current_labels = get_issue_labels(issue_number)
            # Remove run failure labels
            new_labels = [lbl for lbl in current_labels if lbl not in ("New Run Failure", "Ongoing Run Failure")]
            if "Recent Successful Run" not in new_labels:
                new_labels.append("Recent Successful Run")
            update_issue_labels(issue_number, new_labels)

            print(Fore.GREEN + f"Added success run comment to existing issue #{issue_number} for '{issue_title}' (Recent Successful Run).")
        else:
            print(Fore.YELLOW + f"No active issue for '{issue_title}' and run is successful. No issue created.")

# -----------------------------------
# Summary Generation
# -----------------------------------
def generate_summary(jobs_to_process):
    summary = []
    summary.append("**DBT Job Error Summary**")
    summary.append("---------------------------------------------------------------------------------------")
    summary.append("| Project Name       | Job Name              | Run ID    | # of Errors/Warns |")
    summary.append("|--------------------|-----------------------|-----------|--------------------|")

    project_name_cache = {}

    for job_id in jobs_to_process:
        job_details = get_job_details(job_id)
        job_name = job_details.get("name", f"Job {job_id}")
        project_id = job_details.get("project_id", "")

        if project_id not in project_name_cache and project_id:
            project_data = get_project_details(project_id)
            project_name_cache[project_id] = project_data.get("name", f"Project {project_id}")
        project_name = project_name_cache.get(project_id, "Unknown Project")

        run = get_most_recent_run_for_job(job_id)
        if not run:
            run_id = "None"
            error_count = "No runs"
        else:
            run_id = run["id"]
            run_results_data = get_run_results(run_id)
            results = run_results_data.get("results", [])
            error_count = sum(1 for r in results if r.get("status") in ("error", "fail", "warn"))

        summary.append(
            f"| {project_name[:18]:<18} "
            f"| {job_name[:21]:<21} "
            f"| {str(run_id)[:9]:<9} "
            f"| {str(error_count):<18} |"
        )

    summary.append("---------------------------------------------------------------------------------------\n")

    summary.append("**Open GitHub Issues**")
    summary.append("---------------------------------------------------------------------------------------------------------------------")
    summary.append("| Issue Title                        | Link                                                             | State   | Labels               |")
    summary.append("|------------------------------------|------------------------------------------------------------------|---------|----------------------|")

    open_issues_url = f"https://api.github.com/repos/{GITHUB_OWNER}/{GITHUB_REPO_NAME}/issues?state=open&per_page=100"
    resp = requests.get(open_issues_url, headers=GITHUB_HEADERS)
    resp.raise_for_status()
    open_issues = resp.json()

    for issue in open_issues:
        if "pull_request" in issue:
            continue
        title = issue.get("title", "Unknown Title")
        html_url = issue.get("html_url", "")
        state = issue.get("state", "unknown")
        labels = ", ".join(lbl["name"] for lbl in issue.get("labels", []))

        summary.append(
            f"| {title[:32]:<32} "
            f"| {html_url[:64]:<64} "
            f"| {state:<7} "
            f"| {labels[:20]:<20} |"
        )

    summary.append("---------------------------------------------------------------------------------------------------------------------\n")
    summary.append(f"For more details or to open new issues, visit:\n<https://github.com/{GITHUB_OWNER}/{GITHUB_REPO_NAME}/issues>")

    return "\n".join(summary)

# -----------------------------------
# Main Function
# -----------------------------------
def main(full_refresh=False, all_production_jobs=False):
    """
    Main logic to process dbt jobs and update/create GitHub issues.
    :param full_refresh: If True, ignore the run tracker and reprocess all runs.
    :param all_production_jobs: If True, discover every job in a production environment
                                for each dbt project, ignoring DBT_JOB_IDS.
    """
    tracker_data = load_run_tracker()
    last_processed_run_id_map = tracker_data.get("last_processed_run_id", {})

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

    for job_id in jobs_to_process:
        job_details = get_job_details(job_id)
        job_name = job_details.get("name", f"Job {job_id}")
        project_id = job_details.get("project_id")

        print(Fore.MAGENTA + f"Processing Job ID {job_id} ({job_name}) ...")
        if not project_id:
            print(Fore.MAGENTA + f"Project ID not found for Job ID {job_id}. Skipping.")
            continue

        run = get_most_recent_run_for_job(job_id)
        if not run:
            print(Fore.MAGENTA + f"No runs found for Job ID {job_id}")
            continue

        run_id = run["id"]
        execution_time = run.get("created_at", "")

        # If not full refresh, skip if this run ID was already processed
        if not full_refresh and last_processed_run_id_map.get(str(job_id)) == run_id:
            print(Fore.YELLOW + "Latest job run already processed. Skipping.")
            continue

        # Process the run results
        run_results_data = get_run_results(run_id)
        results = run_results_data.get("results", [])
        failing_results = [r for r in results if r.get("status") in ("error", "fail", "warn")]

        if len(failing_results) > 1:
            if TEST_MODE:
                # Only process the first failing model
                first_fail = failing_results[0]
                error_message = first_fail.get("error") or first_fail.get("message") or "No error message provided."
                handle_run(
                    first_fail.get("unique_id", ""),
                    run_id,
                    execution_time,
                    is_failure=True,
                    error_message=error_message,
                    compiled_code=first_fail.get("compiled_code", ""),
                    project_id=project_id
                )
            else:
                # Process all failing models
                for result in failing_results:
                    error_message = result.get("error") or result.get("message") or "No error message provided."
                    handle_run(
                        result.get("unique_id", ""),
                        run_id,
                        execution_time,
                        is_failure=True,
                        error_message=error_message,
                        compiled_code=result.get("compiled_code", ""),
                        project_id=project_id
                    )
        elif len(failing_results) == 1:
            single_fail = failing_results[0]
            error_message = single_fail.get("error") or single_fail.get("message") or "No error message provided."
            handle_run(
                single_fail.get("unique_id", ""),
                run_id,
                execution_time,
                is_failure=True,
                error_message=error_message,
                compiled_code=single_fail.get("compiled_code", ""),
                project_id=project_id
            )
        else:
            # Everything successful – handle each model's success
            for result in results:
                status = result.get("status")
                unique_id = result.get("unique_id", "")
                compiled_code = result.get("compiled_code", "")
                error_message = result.get("error") or result.get("message") or "No error message provided."

                if status in ("error", "fail", "warn"):
                    handle_run(
                        unique_id,
                        run_id,
                        execution_time,
                        is_failure=True,
                        error_message=error_message,
                        compiled_code=compiled_code,
                        project_id=project_id
                    )
                elif status == "success":
                    handle_run(
                        unique_id,
                        run_id,
                        execution_time,
                        is_failure=False,
                        error_message=None,
                        compiled_code=compiled_code,
                        project_id=project_id
                    )

        # Update tracker if not full_refresh
        if not full_refresh:
            last_processed_run_id_map[str(job_id)] = run_id

    if not full_refresh:
        tracker_data["last_processed_run_id"] = last_processed_run_id_map
        save_run_tracker(tracker_data)

    print("\n" + generate_summary(jobs_to_process))
    print(Style.RESET_ALL + "Process complete.")

# -----------------------------------
# Entry Point
# -----------------------------------
if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Script to manage dbt Cloud job runs and GitHub issues.")
    parser.add_argument(
        "--full_refresh",
        action="store_true",
        help="Ignore the run tracker and reprocess all jobs and runs."
    )
    # New flag for auto-discovering production jobs
    parser.add_argument(
        "--all-production-jobs",
        action="store_true",
        help="Automatically discover all jobs tied to production environments (ignores DBT_JOB_IDS)."
    )
    args = parser.parse_args()

    main(full_refresh=args.full_refresh, all_production_jobs=args.all_production_jobs)

