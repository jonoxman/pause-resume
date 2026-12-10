# Dashboard Quick Start

You can run the entire job search pipeline from the local web dashboard (`http://127.0.0.1:8765`) without running terminal commands after launching it once:

1. **Launch & Verify Setup**:
   - Double-click `launch_dashboard.bat` (or run `launch_dashboard.bat` once) to open `http://127.0.0.1:8765`.
   - Open the **Operations** tab and click **Check Setup** under **Setup Health Check** to verify Python, `pdflatex`, `agy` CLI, Patchright, and your config files.
2. **Set Up Profile & Settings**:
   - Open **Profile** to edit your **Header** (including **Pinned Sections** and **Restore Defaults**), **Experience**, **Education**, **Publications**, **Skills**, **Projects**, and **Template** (using the compact rich/raw LaTeX editor or **Import Existing Single-Column .tex Resume**), then click **Preview PDF** in **Base Resume Preview**.
   - Open **Profile -> App Profile** to review inherited fields (`Pulled from Resume`) and set work authorization, Equal Employment defaults, and `never_auto_fill` topics.
   - Open **Settings** to configure **AI & Pipeline**, **AI Instructions** (custom prompt overrides with **Save** / **Reset to Default**), **Browser** (including **Auto-Draft Unmatched Questions (AI)**), **Detection**, and **System**.
3. **Configure Sources & Filters**:
   - Open **Sources** to add or bulk-import boards (**Boards** + **Bulk Import Company Career Pages**), paste manual job URLs (**Manual Job Links (`jobs.txt`)** -> **Save Links** / **Import Links Now**), and configure **Feeds & APIs**, **JobSpy**, and **Discovery**. (You can also jump directly to **Sources -> Boards** by clicking the **Active Boards** topbar KPI tile.)
   - Open **Filters** to create, activate, and save filter presets (role titles, skills, blocked words, experience, locations, and minimum fit score).
4. **Find Jobs**:
   - Click the **Find Jobs** topbar Quick-Action tile to discover across all enabled sources, or open **Operations -> Find Jobs (Discovery Only)** to choose a specific source (`All Sources`, `ATS Boards`, `JobSpy`, `Remote Feeds`, `API Aggregators`) and monitor progress in **Live Task Monitor**.
5. **Filter Jobs**:
   - Click the **Filter** topbar Quick-Action tile, or click **Refilter** in the **Jobs** tab to apply your active **Filters** preset.
6. **Review & Score Jobs**:
   - Open **Jobs** to search, sort, and filter by Status, ATS Type, Min Fit, or Login; toggle **Convert pay to annual** to normalize hourly/monthly compensation in the **Pay** column.
   - Select any job to inspect its **Job Posting**, split **Fit Assessment** (**Deterministic Fit Score** with **Recalculate Deterministic Fit**, and **AI Fit Assessment** with **Recalculate AI Fit**), and **Notes & Follow-Up** (**Follow-Up Date**, **Personal Notes**, **Save Notes**).
   - Use **+ Add Job** for ad-hoc URLs or `===JOB===-`separated descriptions, select checkboxes to run **Bulk Actions** (**Skip Selected**, **Defer Selected**, **Tailor Selected**, **Delete Selected**), or click **Export Spreadsheet** to download a CSV.
7. **Batch Tailor Resumes**:
   - Click the **Batch Tailor** topbar Quick-Action tile, or open **Operations -> Batch Tailoring** and choose `Tailor 5`, `Tailor 10`, `Tailor 20`, `Tailor All`, or **Run Custom**.
   - To tailor or regenerate a single job, click **Generate** (or **Regenerate**) in its **Tailored Resume PDF** panel.
8. **Review Q&A Answers**:
   - Click the **Review Answers** topbar Quick-Action tile or open the **Q&A** tab to search the **Answer Pool**, filter by tag (`All Tags`, `Human`, `Auto`), add new entries (**+ Add Answer**), or edit `Auto` answers (which automatically promotes them to `Human`).
9. **Batch Apply**:
   - Click the **Batch Apply** topbar Quick-Action tile, or open **Operations -> Batch Apply**, set **Job Limit** and **Parallel Tabs**, and click **Batch Apply** (or click **Apply** on an individual job under **Review Actions**).
   - Review each prefilled browser window, submit manually if ready, and record the result in **Review Actions** (**Submitted**, **Defer**, **Skip**, **Failed**).
10. **Track Outcomes & Analytics**:
    - Update **Application Outcome & Follow-Up** (**Lifecycle Status**, **Follow-Up Date**, **Interview Stage**, **Outcome Notes**, and **Prefer** / **Block** company overrides) in the **Jobs** detail pane.
    - Open **Analytics** to inspect the **Pipeline Conversion Funnel**, **Daily Pipeline Runs**, **Latest Daily Digest** (with the **Past Digests** date picker), **Fit Score Tiers**, and **Source & ATS Breakdown**.
    - Watch the topbar **Notifications** tile for alerts (such as `profile_outdated` after editing your Resume Bank) and the **AI Quota** bar for 5-hour / weekly usage across your configured model families.
11. **Run Maintenance, Scheduling & Backups**:
    - Click the **Maintenance** topbar Quick-Action tile, or open **Operations -> Pipeline Maintenance** to run **Run All Maintenance**, **Check Broken Links**, **Mark Ghosted**, or **Clean Up Old Files** (toggle **Preview Only (Dry Run)** first to simulate).
    - Use **Operations -> Database Backups & Restore** (**Backup DB**, restore, or delete snapshots), **Settings -> System -> Windows Task Scheduler** (**Check Status**, **Enable Schedule**, **Disable Schedule**), and **Operations -> Danger Zone** when you need to reset data.
