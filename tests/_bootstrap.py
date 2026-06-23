"""Put the repo root on sys.path so tests can `import src...` with no install."""
import os
import sys

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

MLS_CSV = os.path.join(REPO_ROOT, "data", "miami_mls_listings.csv")
INQUIRIES = os.path.join(REPO_ROOT, "data", "sample_buyer_inquiries.json")
