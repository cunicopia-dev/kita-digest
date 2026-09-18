"""
Minimal working example: run the digest pipeline end-to-end without AWS.

Run:  python example/hello_digest.py
Renders the digest to stdout (HTML saved to /tmp, text body shown) and skips
the SES send. Wire real selectors in digest/pipeline.py::get_selectors and set
ENVIRONMENT=prod + SENDER_EMAIL to send for real.
"""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from digest.pipeline import DigestGenerator, get_selectors


def main():
    generator = DigestGenerator(selectors=get_selectors(),
                                digest_name="Example Digest")
    digest = generator.generate()
    print(json.dumps({k: v for k, v in digest.items()
                      if k != "email"}, indent=2, default=str))
    print("\n----- TEXT BODY -----\n")
    print(digest["email"]["text"])
    html_path = "/tmp/digest_preview.html"
    Path(html_path).write_text(digest["email"]["html"])
    print(f"\nHTML written to {html_path}")


if __name__ == "__main__":
    main()
