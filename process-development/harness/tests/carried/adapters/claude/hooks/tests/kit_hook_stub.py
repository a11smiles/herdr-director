"""Deliberately wrong entry point for #2034's immutable red-first evidence.

The runner uses this only with --red-stub, before any adapter implementation.
All three adapters' signature is main() -> hook exit status, with stdin JSON.
"""
def main():
    print('{"systemMessage": "unwired"}')
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
