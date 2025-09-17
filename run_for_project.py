#!/usr/bin/env python3
"""
Wrapper script to run dbt error monitoring for a specific project.
This script is designed to be called from GitHub Actions in each repo.
"""
import os
import sys
from pathlib import Path

# Add the directory containing the main script to Python path
script_dir = Path(__file__).parent
sys.path.insert(0, str(script_dir))

from auto_create_update_github_issues import main, setup_project_config

def run_for_repo():
    """
    Run error monitoring for the current repository.
    Uses environment variables to determine the project and repo.
    """
    # Get project name from environment (set by GitHub Actions)
    project_name = os.getenv("DBT_PROJECT_NAME")
    if not project_name:
        print("ERROR: DBT_PROJECT_NAME environment variable must be set")
        sys.exit(1)

    if project_name not in ["dbt_cloud", "roy_kent"]:
        print(f"ERROR: Unknown project name: {project_name}")
        sys.exit(1)

    print(f"Running dbt error monitoring for project: {project_name}")

    # Run the main function with the specified project
    main(project_name=project_name)

if __name__ == "__main__":
    run_for_repo()