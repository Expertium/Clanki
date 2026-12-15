// Copyright: Ankitects Pty Ltd and contributors
// License: GNU AGPL, version 3 or later; http://www.gnu.org/licenses/agpl.html

export const changePreviewHTMLView = (): void => {
    const activeElement = document.activeElement!;
    if (!activeElement || !activeElement.id.includes("--")) {
        return;
    }

    const noteId = activeElement.id.split("--")[0];
    const divId = `${noteId}--div`;
    const textAreaId = `${noteId}--textarea`;
    const divElement = document.getElementById(divId)!;
    const textAreaElement = document.getElementById(textAreaId)! as HTMLTextAreaElement;

    const showDiv = divElement.style.display == "none";
    divElement.style.display = showDiv ? "block" : "none";
    textAreaElement.style.display = showDiv ? "none" : "block";
    (showDiv ? divElement : textAreaElement).focus();
};
