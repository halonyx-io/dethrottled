"""Keep the standalone server CLI; load stack tooling without importing the API."""
import sys


def main():
    if sys.argv[1:2] == ['stack']:
        from .stack import main as stack_main
        raise SystemExit(stack_main(sys.argv[2:]))
    if sys.argv[1:2] == ['routes']:
        from .routes_cli import main as routes_main
        raise SystemExit(routes_main(sys.argv[2:]))
    if sys.argv[1:2] == ['mcp']:
        from .mcp_stdio import main as mcp_main
        raise SystemExit(mcp_main(sys.argv[2:]))
    if sys.argv[1:2] == ['dpr']:
        from .dpr_cli import main as dpr_main
        raise SystemExit(dpr_main(sys.argv[2:]))
    from .server import main as serve
    return serve()
