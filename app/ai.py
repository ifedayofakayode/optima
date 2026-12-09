from openai import OpenAI

from app.config import OPENAI_API_KEY

client = OpenAI(api_key=OPENAI_API_KEY, timeout=60) if OPENAI_API_KEY else None


def get_openai_client():
    if client is None:
        raise RuntimeError("OPENAI_API_KEY is not configured")
    return client
