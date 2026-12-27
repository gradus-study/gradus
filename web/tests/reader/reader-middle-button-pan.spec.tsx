// MIT-licensed project file (not derived from DeepTutor sources).
import { fireEvent, screen, within } from "@testing-library/react";
import { describe, expect } from "vitest";
import { readerTest as it } from "../helpers/reader";
import {
  GalleryReaderDataSource,
  fireAuxClick,
  flushReaderEffects,
  makeScrollable,
  renderReader,
  scrollContainer,
  setupReaderSurfaceHooks,
} from "../helpers/minimal-reader";

describe("reader surface", () => {
  setupReaderSurfaceHooks();

  it("leaves left, pen and touch presses to their own behaviour", async () => {
    renderReader("synth-p-1");
    await screen.findByRole("heading", { name: "涨潮之前" });
    await flushReaderEffects();
    const scroll = makeScrollable(scrollContainer());
    scroll.scrollLeft = 300;
    scroll.scrollTop = 900;

    expect(
      fireEvent.pointerDown(scroll, {
        button: 0,
        pointerType: "mouse",
        pointerId: 21,
        clientX: 400,
        clientY: 300,
      }),
    ).toBe(true);
    fireEvent.pointerMove(scroll, {
      pointerId: 21,
      clientX: 300,
      clientY: 200,
    });
    expect(scroll.scrollLeft).toBe(300);
    expect(scroll.scrollTop).toBe(900);
    expect(document.body.style.cursor).toBe("");

    // Pen and touch never pan, even when they report the middle button.
    for (const pointerType of ["pen", "touch"]) {
      expect(
        fireEvent.pointerDown(scroll, {
          button: 1,
          pointerType,
          pointerId: 22,
          clientX: 400,
          clientY: 300,
        }),
      ).toBe(true);
      expect(document.body.style.cursor).toBe("");
    }
  });

  it("does not intercept the middle button when the content fits", async () => {
    renderReader("synth-p-1");
    await screen.findByRole("heading", { name: "涨潮之前" });
    await flushReaderEffects();
    const scroll = scrollContainer();
    scroll.scrollTop = 40;

    expect(
      fireEvent.pointerDown(scroll, {
        button: 1,
        pointerType: "mouse",
        pointerId: 31,
        clientX: 400,
        clientY: 300,
      }),
    ).toBe(true);
    expect(fireEvent.mouseDown(scroll, { button: 1 })).toBe(true);
    expect(fireAuxClick(scroll)).toBe(true);
    fireEvent.pointerMove(scroll, {
      pointerId: 31,
      clientX: 200,
      clientY: 100,
    });
    expect(scroll.scrollTop).toBe(40);
    expect(document.body.style.cursor).toBe("");
    expect(document.body.style.userSelect).toBe("");
  });

  it("steps the lightbox zoom with ctrl+wheel", async () => {
    renderReader("g-p-1", {
      layout: "paged",
      dataSource: new GalleryReaderDataSource(),
      userId: "lightbox-user",
    });
    fireEvent.click(await screen.findByRole("button", { name: "Figure A" }));
    const dialog = await screen.findByRole("dialog");
    expect(within(dialog).getByText("100%")).toBeInTheDocument();

    expect(fireEvent.wheel(dialog, { deltaY: -100, ctrlKey: true })).toBe(
      false,
    );
    expect(within(dialog).getByText("125%")).toBeInTheDocument();

    for (let step = 0; step < 20; step += 1) {
      fireEvent.wheel(dialog, { deltaY: -100, ctrlKey: true });
    }
    expect(within(dialog).getByText("600%")).toBeInTheDocument();

    fireEvent.keyDown(dialog, { key: "0", ctrlKey: true });
    expect(within(dialog).getByText("100%")).toBeInTheDocument();
  });

  it("pans a zoomed lightbox image with the middle button", async () => {
    renderReader("g-p-1", {
      layout: "paged",
      dataSource: new GalleryReaderDataSource(),
      userId: "lightbox-user",
    });
    fireEvent.click(await screen.findByRole("button", { name: "Figure A" }));
    const dialog = await screen.findByRole("dialog");
    const image = within(dialog).getByRole("img");
    const transform = () => (image as HTMLImageElement).style.transform;

    // At fit the image cannot pan, so the middle press is left alone.
    expect(
      fireEvent.pointerDown(image, {
        button: 1,
        pointerType: "mouse",
        pointerId: 41,
        clientX: 200,
        clientY: 200,
      }),
    ).toBe(true);
    fireEvent.pointerUp(image, { pointerId: 41 });
    expect(transform()).toBe("translate(0px, 0px) scale(1)");

    fireEvent.click(within(dialog).getByRole("button", { name: "Zoom in" }));
    expect(
      fireEvent.pointerDown(image, {
        button: 1,
        pointerType: "mouse",
        pointerId: 42,
        clientX: 200,
        clientY: 200,
      }),
    ).toBe(false);
    expect(image).toHaveClass("cursor-grabbing");

    fireEvent.pointerMove(image, { pointerId: 42, clientX: 170, clientY: 180 });
    expect(transform()).toBe("translate(-30px, -20px) scale(1.25)");

    fireEvent.pointerUp(image, { pointerId: 42, clientX: 170, clientY: 180 });
    expect(image).toHaveClass("cursor-grab");
    // A middle drag never turns the page, however far it travels.
    expect(within(dialog).getByRole("img")).toHaveAttribute("alt", "Figure A");
  });
});
