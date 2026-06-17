"""Start cicd-agent with proxy environment variables cleared."""
import os
import sys

# Aggressively clear all proxy-related environment variables
proxy_keys = [
    'http_proxy', 'https_proxy', 'all_proxy', 'no_proxy',
    'HTTP_PROXY', 'HTTPS_PROXY', 'ALL_PROXY', 'NO_PROXY',
]
for key in proxy_keys:
    os.environ.pop(key, None)

# Set NO_PROXY to bypass proxy for all hosts
os.environ['NO_PROXY'] = '*'
os.environ['no_proxy'] = '*'

# Disable Windows proxy at the registry level for this process
try:
    import winreg
    key = winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                         r"Software\Microsoft\Windows\CurrentVersion\Internet Settings",
                         0, winreg.KEY_WRITE)
    winreg.SetValueEx(key, "ProxyEnable", 0, winreg.REG_DWORD, 0)
    winreg.CloseKey(key)
    print("[start_no_proxy] Disabled Windows IE proxy in registry")
except Exception as e:
    print(f"[start_no_proxy] Could not disable Windows IE proxy: {e}")

# Monkey-patch requests to disable proxy trust BEFORE any other imports
import requests
_orig_init = requests.Session.__init__
def _patched_init(self, *args, **kwargs):
    _orig_init(self, *args, **kwargs)
    self.trust_env = False
    self.proxies = {'http': '', 'https': ''}
requests.Session.__init__ = _patched_init
print("[start_no_proxy] Monkey-patched requests.Session to disable proxy")

# Set required env vars (load from environment if available, else use defaults)
os.environ.setdefault('DASHSCOPE_API_KEY', os.environ.get('DASHSCOPE_API_KEY', ''))
os.environ.setdefault('GITLAB_URL', os.environ.get('GITLAB_URL', 'http://localhost:8929'))
os.environ.setdefault('GITLAB_TOKEN', os.environ.get('GITLAB_TOKEN', ''))
os.environ.setdefault('WEBHOOK_HOST', os.environ.get('WEBHOOK_HOST', '0.0.0.0'))
os.environ.setdefault('WEBHOOK_PORT', os.environ.get('WEBHOOK_PORT', '8000'))
os.environ.setdefault('WEBHOOK_SECRET', os.environ.get('WEBHOOK_SECRET', ''))

# Change to project directory
os.chdir(r'E:\projects\cicd-agent')

# Import and run the server
from cicd_agent.server import run_server

if __name__ == '__main__':
    run_server()
