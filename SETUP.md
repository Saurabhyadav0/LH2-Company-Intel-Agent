# Deploying it

Everything here is on a free tier. Keep the keys out of the repo and out of chat.

1. **Google Sheet.** In [Google Cloud Console](https://console.cloud.google.com), create a project, enable the
   *Google Sheets API*, create a service account, and add a JSON key to it. Create a sheet, rename its tab to
   `Companies`, and import `sheet_template.csv`. Share it with the service account's email as **Editor**, then set
   *Anyone with the link* to **Editor** for the reviewers.
2. **Database.** Create a project at [neon.tech](https://neon.tech) and copy the connection string. Tables are created
   on first use.
3. **LLM keys.** One from [Google AI Studio](https://aistudio.google.com), one from [Groq](https://console.groq.com).
4. **GitHub.** Push to a public repo with `main` as the default branch. Under Settings → Secrets and variables →
   Actions, add `DATABASE_URL`, `SHEET_ID`, `GOOGLE_SERVICE_ACCOUNT_JSON`, `GEMINI_API_KEY` and `GROQ_API_KEY`.
   `SHEET_ID` is the part of the sheet's URL between `/d/` and `/edit`.
5. **Test the worker.** Actions → Pipeline → Run workflow. The sheet should fill in.
6. **Dispatch token.** Create a fine-grained personal access token limited to this repo, with *Actions: Read and write*.
7. **Render.** New → Blueprint → choose the repo, and fill in the values it asks for. `GITHUB_REPO` is `owner/name` and
   `GITHUB_DISPATCH_TOKEN` is the token from step 6. The LLM keys are not needed here.
8. **Final check.** Open the Render URL, add a company to the sheet and wait. Then put the three links in the README.

GitHub pauses scheduled workflows in public repos after 60 days without activity; re-enable it in the Actions tab.
