import argparse
import sys
import traceback
import fetch_tw_market
import fetch_us_global
import fetch_news


def main():
    parser = argparse.ArgumentParser(description="StockRadar Data Pipeline")
    parser.add_argument(
        "--task",
        choices=["all", "tw", "us_global", "news"],
        default="all",
        help="選擇要執行的資料抓取任務",
    )
    args = parser.parse_args()

    tasks = []
    if args.task in ("all", "tw"):
        tasks.append(("tw", fetch_tw_market.run))
    if args.task in ("all", "us_global"):
        tasks.append(("us_global", fetch_us_global.run))
    if args.task in ("all", "news"):
        tasks.append(("news", fetch_news.run))

    failed = []
    for name, fn in tasks:
        try:
            fn()
        except Exception as exc:
            print(f"[ERROR] Task '{name}' crashed: {exc}", file=sys.stderr)
            traceback.print_exc()
            failed.append(name)

    # 任一任務失敗都回傳非 0，讓 Actions 顯示紅燈（成功任務的資料仍會由 workflow 提交）
    if failed:
        print(f"[ERROR] Failed tasks: {', '.join(failed)}", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
