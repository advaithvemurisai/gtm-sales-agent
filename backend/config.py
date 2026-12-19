import os


CLAUDE_MODEL = os.getenv("ANTHROPIC_MODEL", "claude-sonnet-5-5")
# Every LLM call is a short structured read or a few paragraphs of wording; low effort keeps them fast. Sonnet 5.5
# thinks adaptively, so the token headroom leaves room for that and a response is never cut off mid-JSON.
EXTRACTION_EFFORT = os.getenv("ANTHROPIC_EFFORT", "low")
EXTRACTION_MAX_TOKENS = int(os.getenv("ANTHROPIC_MAX_TOKENS", "8000"))

# Tavily returns raw result snippets with their URLs; the free plan covers 1,000 basic searches a month.
TAVILY_SEARCH_URL = "https://api.tavily.com/search"
SEARCH_MAX_RESULTS = 5

# Keep one slow upstream call from holding a request open; the SDK retries 429s (honouring retry-after) and 5xx.
REQUEST_TIMEOUT_SECONDS = 60
MAX_RETRIES = 2
SEARCH_TIMEOUT_SECONDS = 30
MAX_COMPANY_NAME_LENGTH = 120
MAX_PRODUCT_DESCRIPTION_LENGTH = 2000
MAX_EVIDENCE_CHARS = 3500  # per source, when raw search text goes into an LLM prompt
