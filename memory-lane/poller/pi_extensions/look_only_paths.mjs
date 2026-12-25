// Plain JavaScript, so that any node can test it.
//
// Which files a look-only turn may read, on Pi: the same rule Claude Code gets from ALLOWED and DENIED in
// mood_poller.py. Pi's --tools chooses which tools there are, not where they reach, so its read, grep, find and
// ls took any path the emergent's user can open. pi_harness loads this with `-e` on look-only wakes alone.
//
// Pi asks every tool_call handler before a tool runs, the calls a codemode script makes included
// (agent-session.js _beforeToolCall, Pi 1.5.2). A handler that throws blocks the call, so a fault here refuses.
//
// The path checked is the path opened: it is resolved here, symlinks and all, and written back into the call,
// so nothing in how Pi reads a path (~, a leading @, odd spaces) can make the two differ.

import { realpathSync } from "node:fs";
import { homedir } from "node:os";
import { basename, dirname, isAbsolute, join, resolve, sep } from "node:path";

export const FILE_TOOLS = new Set(["read", "grep", "find", "ls"]);
const ROOTS = () => [join(homedir(), "workspace"), "/moods"].map(real);
// DENIED's names, matched against each part of the path below its root.
const SECRET = [/^\.env(\..*)?$/i, /^secrets$/i, /vault/i, /\.pem$/i, /^id_rsa/i, /^id_ed25519/i];

/** The path with its symlinks followed; for one that isn't there, its nearest parent's, with the rest after it. */
function real(path) {
	try {
		return realpathSync(path);
	} catch {
		const up = dirname(path);
		return up === path ? path : join(real(up), basename(path));
	}
}

const secret = (path) => path.split(sep).some((part) => SECRET.some((s) => s.test(part)));

/** The real path a look-only turn may open for `asked`, or null. */
export function allowed(asked, cwd) {
	let path = typeof asked === "string" && asked ? asked : ".";
	if (path.startsWith("@")) path = path.slice(1);
	if (path === "~" || path.startsWith("~/")) path = join(homedir(), path.slice(1));
	const lexical = isAbsolute(path) ? resolve(path) : resolve(cwd, path);
	const opened = real(lexical);
	for (const root of ROOTS()) {
		if (opened !== root && !opened.startsWith(root + sep)) continue;
		// By the name it was asked for as well: a link's own name can say what it holds.
		return secret(opened.slice(root.length)) || secret(basename(lexical)) ? null : opened;
	}
	return null;
}

/** grep's output less the lines from files a turn may not read: a search of a directory opens them all. */
export function withoutSecrets(text) {
	return text
		.split("\n")
		.filter((line) => {
			const from = /^(.*?)(?::\d+: |-\d+- )/.exec(line);
			return !from || !secret(from[1]);
		})
		.join("\n");
}

export default function lookOnlyPaths(pi) {
	pi.on("tool_call", (event, ctx) => {
		if (!FILE_TOOLS.has(event.toolName)) return;
		const path = allowed(event.input.path, ctx.cwd);
		if (path === null) {
			return {
				block: true,
				reason: "A look-only turn reads files under ~/workspace and /moods, and none that hold secrets.",
			};
		}
		event.input.path = path;
	});

	pi.on("tool_result", (event) => {
		if (event.toolName !== "grep") return;
		return {
			content: event.content.map((c) => (c.type === "text" ? { ...c, text: withoutSecrets(c.text) } : c)),
		};
	});
}
