// Fake agent: reads its config dir from CLAUDE_CONFIG_DIR (like the real CLI does),
// reads a fake credential file there, and prints which account it sees. No network.
const fs = require("fs");
const path = require("path");
const dir = process.env.CLAUDE_CONFIG_DIR;
if (!dir) { console.log("FAIL: CLAUDE_CONFIG_DIR not set"); process.exit(2); }
const credFile = path.join(dir, ".fake", "credentials.json");
let cred;
try { cred = JSON.parse(fs.readFileSync(credFile, "utf8")); }
catch (e) { console.log("SIGNED OUT: no credential file in " + dir); process.exit(1); }
console.log("config dir: " + dir);
console.log("account: " + cred.account + " (fake)");
console.log("token: " + cred.token.slice(0, 6) + "... (fake, truncated)");
const others = fs.readdirSync(path.dirname(dir)).filter(n => n !== path.basename(dir));
console.log("sibling dirs visible to agent: " + (others.length ? others.join(", ") : "none checked"));
