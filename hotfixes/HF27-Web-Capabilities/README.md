# HF27 Opt-in Web Capabilities Hotfix

For **coordinator only**, based on recognized HF26-R2 `mcp_gateway_v56.py` and `agent_runner_v57.py` checksums.

```sh
sudo bash Apply-HF27-Web.sh --check --coordinator
sudo bash Apply-HF27-Web.sh --apply --coordinator
sudo bash Apply-HF27-Web.sh --provision --coordinator
# Configure /etc/aim-os/web-mcp.env with a search provider credential
sudo bash Apply-HF27-Web.sh --enable --coordinator
```

Disabled by default. Installs no executable under Open WebUI and never exposes privileged AIM OS MCP host-management tools to general model users. Use the **web-only MCP port 18091**, not operator port 18090. See full source `docs/HF27-WEB-RESEARCH.md` for required network protections, Open WebUI integration and rollback.
