import sys
import logging
from pathlib import Path
import importlib.util

# The interface build, inside the application.
UI_BUILD = "eye/ui/react/dist/index.html"

# Backends that run on this machine, with no API key.
LOCAL_BACKENDS = ("ollama", "lm_studio", "vllm")


class SystemDiagnostics:
    """
    Performs system integrity checks for the EYE AI Assistant.
    """
    
    def __init__(self, config_manager=None, credential_manager=None):
        self.config_manager = config_manager
        self.credential_manager = credential_manager
        self.logger = logging.getLogger(__name__)
        
    def run_full_check(self):
        """Run all diagnostic checks and return a summary."""
        results = {
            "ui": self.check_ui_artifacts(),
            "sdks": self.check_backend_sdks(),
            "environment": self.check_environment(),
            "config": self.check_config_integrity()
        }
        return results
        
    def check_ui_artifacts(self):
        """Verify React frontend build artifacts exist."""
        # Check standard dist path
        ui_path = Path(__file__).parent.parent / "ui" / "react" / "dist" / "index.html"
        
        # Also check relative to workspace if running in dev
        alt_ui_path = Path("eye/ui/react/dist/index.html")
        
        exists = ui_path.exists() or alt_ui_path.exists()

        # No absolute path is shown: the diagnostics are read on screen and
        # pasted into support requests, and the install folder (a user name,
        # a drive layout) is nobody else's business. The path is the one
        # inside the application.
        return {
            "name": "UI Interface",
            "status": "PASS" if exists else "FAIL",
            "message": ("The Eye's interface is installed." if exists
                        else "The Eye's interface files are missing, so its window will not load."),
            "path": UI_BUILD if exists else None
        }
        
    def check_backend_sdks(self):
        """Verify required AI SDKs are installed."""
        sdks = [
            ("google.genai", "Google GenAI (Gemini)"),
            ("openai", "OpenAI"),
            ("anthropic", "Anthropic")
        ]
        
        sdk_results = []
        for module_name, display_name in sdks:
            spec = importlib.util.find_spec(module_name)
            installed = spec is not None
            sdk_results.append({
                "name": display_name,
                "status": "PASS" if installed else "INFO",
                "message": f"{display_name} SDK is installed." if installed else f"{display_name} SDK is missing. {display_name} backend will be unavailable."
            })
            
        return sdk_results
        
    def check_environment(self):
        """Check Python environment details."""
        # No working folder: it is an absolute path (see check_ui_artifacts).
        return {
            "python_version": sys.version,
            "platform": sys.platform,
        }
        
    def check_config_integrity(self):
        """Check if configuration and credentials are set up."""
        if not self.config_manager:
            return {"status": "SKIPPED", "message": "ConfigManager not provided."}
            
        try:
            config = self.config_manager.load_config()
            backend = (config or {}).get("backend")
            if not backend:
                # Said plainly. It read "Configured for None. API Key missing!"
                return {
                    "name": "Configuration",
                    "status": "WARNING",
                    "message": "No AI backend is set up yet. Choose one in the Eye setup to start.",
                    "backend": None
                }

            # Local servers and command-line agents need no API key.
            integration = config.get("integration_type") or "cloud_api"
            if integration != "cloud_api" or backend in LOCAL_BACKENDS:
                key_note = "No API key is needed."
                status = "PASS"
            else:
                has_key = False
                if self.credential_manager:
                    has_key = bool(self.credential_manager.get_credential(f"{backend}_api_key"))
                key_note = "API key found." if has_key else "No API key is saved for it yet."
                status = "PASS" if has_key else "WARNING"

            return {
                "name": "Configuration",
                "status": status,
                "message": f"Set up for {backend}. {key_note}",
                "backend": backend
            }
        except Exception as e:
            return {"status": "FAIL", "message": f"Config error: {str(e)}"}
