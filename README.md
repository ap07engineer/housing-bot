# Ottawa housing bot

1. Create a **public** GitHub repo (Actions minutes are unlimited on public repos; private gets 2000 min/month, which is still enough at 30-min intervals).
2. Upload `housing_bot.py`, `requirements.txt`, and `.github/workflows/housing.yml` keeping that folder path.
3. Discord: Server Settings > Integrations > Webhooks > New Webhook > Copy URL.
4. GitHub repo: Settings > Secrets and variables > Actions > New secret named `DISCORD_WEBHOOK_URL`, paste the URL.
5. Actions tab > housing-bot > Run workflow. Check the log for lines like `[kijiji] ... -> 40 listings`.

If a site shows `-> 0 listings`, it changed its page layout or blocked the request. Run `python housing_bot.py --debug` locally and send me the output.

Tune criteria at the top of `housing_bot.py` (budget, radius, stations).

Note: public repo means `seen.json` (listing IDs) is public. Nothing personal is stored; the webhook stays secret.
