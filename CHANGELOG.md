# Changelog

## 0.1.2

Changed
- **Sign-in has two steps.** Step 1 is your email or username and your password, and it is the only way in; the passwordless passkey sign-in is gone. A right password opens step 2: your passkey (the browser's prompt opens by itself, with a **Try again** button) or, if you have none, the 6-digit code from your authenticator app. **Use another method** shows the code box and the recovery-code box. Step 2 lasts five minutes and reaches nothing else.
- Every account has a password and at least one second factor (a passkey or an authenticator app). Setting up an account (from a temporary password or a recovery code) now asks for a password, then a second factor (a passkey first where passkeys work, or "Use an authenticator app instead"), then the recovery codes.
- **Recovery codes are a download.** **Download .txt** is the main button, and Continue stays off until the codes are downloaded or copied and you tick "I've saved them".
- Account security no longer removes your last second factor, and you can remove the authenticator app when you have a passkey.

Fixed
- Opening a task no longer shows the Run settings popover already open; it opens only with the gear.
- Clicking a task anywhere (Summary, Home, Now, search, the assistant's links) opens the task over the page you are on, with no detour via the board. A link to a task that has moved project still opens it.
- The task window and the assistant drawer have one **Close** button each (no separate back arrow and ✕).

Transitional
- If you signed in before with a passkey and no password, use "First time since the sign-in change? Use your passkey" on the sign-in page once. Crewboss then asks you to choose a password. Accounts that have a password never use this path.

## 0.1.1

New
- One **Run** button on every task. Crewboss picks the runner for you (online, right labels, least busy); a small settings popover changes the profile, labels or runner.
- **Runners for this project** in the project's Settings: tick which runners may take its jobs.
- An **outcome card** after each job: what happened in plain words, the checks run, next steps and remaining work, with **Review the change** or **Run again** (which carries on from the last branch).
- A **live runner view**: watch what the agent says and does while it works (watch only).
- A new **task window**: a Now line, a three-line Summary (What / Done / Left, kept current by the AI and editable by you) and one Timeline of comments, questions and runs.
- A job waiting for you to review agent files now shows as "waiting on you" instead of failing, and carries on once you pin them.
- **Trust these files and run** on the task itself: the project owner reads every agent file the job would load (files that can run things open first) and trusts exactly those in one click. Files that arrive after the page opened are never trusted with them.
- **Mark done** when the last run finished the work, and the assistant can close or move a task (you confirm on a card).
- "Use my runner for task summaries" lives in your account's **Preferences** (every sign-in mode).

Fixed
- Empty files among the agent files (an empty `.gitkeep`, say) no longer block a job for ever.
- A failed run shows one main button, not two; long task titles wrap; failure text is cut at a word, not mid-word.
- Public docs and the tour were brought in line with the product (the old "Run on a PC" wording is gone).
- The release leak check now also compares values, not only file names, so private values cannot slip into a public push.
