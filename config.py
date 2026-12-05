"""Public configuration for the inspection models."""

import os
from pathlib import Path

from dotenv import load_dotenv

load_dotenv(Path(__file__).with_name('.env'), override=False)

OPENAI_API_KEY = os.getenv("OPENAI_API_KEY", "")

ECO_MODEL = "gpt-5.6-luna"
HIGH_ACCURACY_MODEL = "gpt-5.6-terra"
