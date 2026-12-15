// Copyright: Ankitects Pty Ltd and contributors
// License: GNU AGPL, version 3 or later; http://www.gnu.org/licenses/agpl.html

import * as fs from "fs";
import * as path from "path";

function allFilesInDir(directory: string): string[] {
    return fs.readdirSync(directory).flatMap((file) => {
        const fullPath = path.join(directory, file);
        return fs.statSync(fullPath).isDirectory()
            ? allFilesInDir(fullPath)
            : [fullPath];
    });
}

function adjustFiles(): void {
    const root = process.argv[2];
    const typeRe = /(make(Enum|MessageType))\(\n\s+".*",/g;

    const jsFiles = allFilesInDir(root).filter((file) => file.endsWith(".js"));
    for (const file of jsFiles) {
        const contents = fs.readFileSync(file, "utf8");

        // strip out typeName info, which appears to only be required for
        // certain JSON functionality (though this only saves a few hundred
        // bytes)
        const newContents = contents.replace(typeRe, "$1(\"\",");

        if (contents !== newContents) {
            fs.writeFileSync(file, newContents, "utf8");
        }
    }
}

adjustFiles();
