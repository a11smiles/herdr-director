"""Example project callback used by the synthetic train fixtures."""
import re

ENTRY = re.compile(r"commit ([0-9a-f]{8}) has no (?:Lane: [A-Za-z]+|Refs #[1-9][0-9]*) line")


def parse_exemption(body):
    header, _, body = body.lstrip().partition("\n")
    if header.strip() != "### Product-owner delivery exemption":
        return None
    before, opening, remainder = body.partition("```")
    block, closing, after = remainder.partition("```")
    entries = [line for line in block.splitlines() if line.strip()] if opening and closing else []
    prose = "\n".join(line for line in (before + after).splitlines() if not line.startswith("**Wiki entry:**"))
    checks = (("exempt lines", entries), ("quote", re.search(r'"[^"\n]+",? received by \d\d:\d\d:\d\d EST', prose)),
              ("link", re.search(r"https://\S+", prose)))
    return entries, [name for name, present in checks if not present]
