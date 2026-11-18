# CodeGraph AI Copilot Bridge

In desktop VS Code, use **CodeGraph AI: Open with Copilot** from the Command
Palette. Open a trusted workspace first. If prompted, choose the folder where
CodeGraph AI is installed and an existing Python interpreter with its dependencies
installed. A `.venv` beside the app is detected automatically. The app needs a
configured PostgreSQL database. This extension does not install Python or PostgreSQL.

Approve Copilot access and select a model. The extension starts the local backend
and opens the browser, without copying credentials or configuring ports.

Copilot may process questions remotely. This launcher does not send indexed
source snippets. Use **CodeGraph AI: Stop Copilot Session** to stop the local API.
