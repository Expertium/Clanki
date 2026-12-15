// Copyright: Ankitects Pty Ltd and contributors
// License: GNU AGPL, version 3 or later; http://www.gnu.org/licenses/agpl.html

import type { fabric } from "fabric";

type GroupAlign = (group: fabric.ICollection<fabric.Object>) => void;
type SingleAlign = (object: fabric.Object, canvas: fabric.Canvas) => void;

function alignActive(
    canvas: fabric.Canvas,
    alignGroup: GroupAlign,
    alignSingle: SingleAlign,
): void {
    const activeObject = canvas.getActiveObject();
    if (!activeObject) {
        return;
    }

    if (activeObject.type == "activeSelection") {
        if ((activeObject as fabric.ActiveSelection).getObjects().length) {
            alignGroup(activeObject as fabric.ActiveSelection);
        }
    } else {
        alignSingle(activeObject, canvas);
    }

    activeObject.setCoords();
    canvas.renderAll();
}

export const alignLeft = (canvas: fabric.Canvas): void =>
    alignActive(canvas, alignLeftGroup, (object) => object.set({ left: 0 }));

export const alignHorizontalCenter = (canvas: fabric.Canvas): void =>
    alignActive(
        canvas,
        alignHorizontalCenterGroup,
        (object, canvas) => object.set({ left: canvas.width! / 2 - object.width! / 2 }),
    );

export const alignRight = (canvas: fabric.Canvas): void =>
    alignActive(canvas, alignRightGroup, (object, canvas) => object.set({ left: canvas.getWidth() - object.width! }));

export const alignTop = (canvas: fabric.Canvas): void =>
    alignActive(canvas, alignTopGroup, (object) => object.set({ top: 0 }));

export const alignVerticalCenter = (canvas: fabric.Canvas): void =>
    alignActive(
        canvas,
        alignVerticalCenterGroup,
        (object, canvas) => object.set({ top: canvas.getHeight() / 2 - object.height! / 2 }),
    );

export const alignBottom = (canvas: fabric.Canvas): void =>
    alignActive(canvas, alignBottomGroup, (object, canvas) => object.set({ top: canvas.height! - object.height! }));

// group aligns

const alignLeftGroup: GroupAlign = (group) => {
    const objects = group.getObjects();
    const leftmostShape = objects.reduce((leftmost, object) => object.left! < leftmost.left! ? object : leftmost);

    objects.forEach((object) => {
        object.left = leftmostShape.left;
        object.setCoords();
    });
};

const alignRightGroup: GroupAlign = (group) => {
    const objects = group.getObjects();
    const rightmostShape = objects.reduce((rightmost, object) => object.left! > rightmost.left! ? object : rightmost);

    objects.forEach((object) => {
        object.left = rightmostShape.left! + rightmostShape.width! - object.width!;
        object.setCoords();
    });
};

const alignTopGroup: GroupAlign = (group) => {
    const objects = group.getObjects();
    const topmostShape = objects.reduce((topmost, object) => object.top! < topmost.top! ? object : topmost);

    objects.forEach((object) => {
        object.top = topmostShape.top;
        object.setCoords();
    });
};

const alignBottomGroup: GroupAlign = (group) => {
    const objects = group.getObjects();
    const bottommostShape = objects.reduce((bottommost, object) =>
        object.top! + object.height! > bottommost.top! + bottommost.height!
            ? object
            : bottommost
    );

    objects.forEach((object) => {
        if (object !== bottommostShape) {
            object.set({ top: bottommostShape.top! + bottommostShape.height! - object.height! });
            object.setCoords();
        }
    });
};

const alignHorizontalCenterGroup: GroupAlign = (group) => {
    const objects = group.getObjects();
    const leftmostShape = objects.reduce((leftmost, object) => object.left! < leftmost.left! ? object : leftmost);
    const rightmostShape = objects.reduce((rightmost, object) => object.left! > rightmost.left! ? object : rightmost);

    const centerX = (leftmostShape.left! + rightmostShape.left! + rightmostShape.width!) / 2;
    objects.forEach((object) => {
        object.left = centerX - object.width! / 2;
        object.setCoords();
    });
};

const alignVerticalCenterGroup: GroupAlign = (group) => {
    const objects = group.getObjects();
    const topmostShape = objects.reduce((topmost, object) => object.top! < topmost.top! ? object : topmost);
    const bottommostShape = objects.reduce((bottommost, object) => object.top! > bottommost.top! ? object : bottommost);

    const centerY = (topmostShape.top! + bottommostShape.top! + bottommostShape.height!) / 2;
    objects.forEach((object) => {
        object.top = centerY - object.height! / 2;
        object.setCoords();
    });
};
