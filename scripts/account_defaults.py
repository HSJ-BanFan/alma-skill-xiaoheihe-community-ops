"""Local account inference, without online probes or placeholder credentials."""
from xhh_sdk.accounts import AccountStore
from xhh_sdk.config import XhhConfig
from xhh_sdk.exceptions import XhhConfigError

PUBLIC_READS = frozenset({"hot", "feed", "community", "topics", "comments", "replies", "thread",
                          "search", "user", "hashtags", "stories", "banners", "recommended-users"})


def infer(args):
    # An absent root cannot contain accounts. Avoid initializing an OS backend lock.
    store = AccountStore(args.data_dir) if args.data_dir.exists() else None
    accounts = store.list() if store else []
    available = []
    for item in accounts:
        try:
            config = store.get_config(item["alias"], protocol=args.protocol)
        except XhhConfigError:
            continue
        available.append((item["alias"], config))
    if len(available) == 1:
        alias, config = available[0]
        args.account = alias
        config.extra["account_selected"] = {"alias": alias, "auto_selected": True, "basis": "locally_loadable_session"}
        return config
    public = args.command in PUBLIC_READS or (args.command == "post" and args.reader == "auto" and args.protocol is None)
    if not accounts and public and args.protocol in (None, "web"):
        return XhhConfig(pkey="public-reader", heybox_id="0", protocol_mode="web",
                         extra={"public_reader": True, "account_selected": {"alias": None, "auto_selected": False, "public_reader": True}})
    error = XhhConfigError("Choose --account, --config or --env; aliases: "
                           + (", ".join(item["alias"] for item in accounts) or "(none)"),
                           code="account_selection_required")
    error.partial_data = {"aliases": [item["alias"] for item in accounts],
                          "authenticated_aliases": [alias for alias, _ in available]}
    raise error
