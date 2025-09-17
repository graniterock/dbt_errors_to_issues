# dbt Errors to GitHub Issues

Automated monitoring and issue creation for dbt Cloud errors across multiple projects.

## Overview

This tool monitors dbt Cloud environments for model failures and test errors, automatically creating and updating GitHub issues in the appropriate repositories.

## Features

- **Multi-project support**: Handles both `dbt_cloud` and `roy_kent` projects
- **Repo-specific issues**: Creates issues in the repository that owns the failing models
- **Claude sleuthing metadata**: Adds structured metadata for automated investigation
- **Error prioritization**: Categorizes issues by severity and affected systems
- **Recovery detection**: Automatically detects when issues are resolved

## Usage

### Command Line

```bash
# Run for specific project
python auto_create_update_github_issues.py --project dbt_cloud
python auto_create_update_github_issues.py --project roy_kent

# Run for all projects (legacy mode)
python auto_create_update_github_issues.py

# Other options
python auto_create_update_github_issues.py --dry-run --project dbt_cloud
python auto_create_update_github_issues.py --check-recoveries --project roy_kent
```

### GitHub Actions

Use `run_for_project.py` in GitHub Actions workflows:

```yaml
- name: Monitor dbt Errors
  run: python run_for_project.py
  env:
    DBT_PROJECT_NAME: ${{ matrix.project }}
    DBT_CLOUD_API_TOKEN: ${{ secrets.DBT_CLOUD_API_TOKEN }}
    DBT_CLOUD_ACCOUNT_ID: ${{ secrets.DBT_CLOUD_ACCOUNT_ID }}
    GITHUB_API_TOKEN: ${{ secrets.GITHUB_TOKEN }}
```

## Configuration

### Environment Variables

- `DBT_CLOUD_API_TOKEN`: dbt Cloud API token
- `DBT_CLOUD_ACCOUNT_ID`: dbt Cloud account ID
- `GITHUB_API_TOKEN`: GitHub personal access token
- `GITHUB_REPO`: Target repository (auto-detected if not specified)
- `DBT_PROJECT_NAME`: Project name for GitHub Actions wrapper

### Project Configuration

Projects are configured in `auto_create_update_github_issues.py`:

```python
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
```

## Claude Metadata

Issues include structured metadata for automated Claude investigation:

```markdown
## Claude Sleuthing Metadata
<!-- claude-metadata:start -->
- **Error Type**: model_failure | test_failure | model_and_test_failure | unlinked_test_failure
- **Priority**: high | medium | low
- **Project**: dbt_cloud | roy_kent
- **Affected Systems**: dbt | dbt,snowflake | dbt,tableau | dbt,source_systems
- **Auto-Sleuth**: true | false
<!-- claude-metadata:end -->
```

## Integration with da-agent-hub

The Claude sleuthing system in `da-agent-hub` monitors for issues with this metadata and automatically:

1. Triages and prioritizes issues
2. Launches specialized investigation agents
3. Provides detailed analysis and suggested fixes
4. Creates follow-up actions across the data pipeline

## Deployment

1. Deploy to each dbt repository with appropriate GitHub Actions
2. Configure secrets in each repository
3. Setup da-agent-hub webhook monitoring
4. Test end-to-end flow with sample errors
