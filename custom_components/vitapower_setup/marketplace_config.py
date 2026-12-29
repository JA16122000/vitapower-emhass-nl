"""Provide examples for the user. Never read or modify configuration.yaml."""

REPOSITORY = "https://github.com/JA16122000/vitapower-emhass-nl"
CONFIG = "configuration.yaml"
DASHBOARD = {"guided": "vitapower-dashboard.yaml", "monitor": "vitapower-monitor.yaml"}
PACKAGES = tuple("vitapower_" + item for item in ("control", "meters", "nordpool", "planner", "prices", "tibber"))


def manual_yaml(mode):
    """Show a minimal merge example for a new YAML installation."""
    filename = DASHBOARD[mode]
    blocks = []
    if mode == "guided":
        packages = "\n".join(f"    {name}: !include packages/{name}.yaml" for name in PACKAGES)
        blocks.append(f"homeassistant:\n  packages:\n{packages}")
    blocks.append(
        "lovelace:\n  dashboards:\n    vitapower-accu:\n"
        "      mode: yaml\n      title: VitaPower\n      icon: mdi:home-battery\n"
        f"      show_in_sidebar: true\n      filename: {filename}"
    )
    return "\n\n".join(blocks)
