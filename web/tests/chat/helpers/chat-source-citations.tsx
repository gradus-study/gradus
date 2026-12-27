// Modified by the Gradus project, 2026.
// Citation clicks record whether panel handling permits the browser's default navigation.
import { fireEvent } from "@testing-library/react";
import { useEffect } from "react";

import { useReaderTabOpener, type ReaderTabController } from "@/context/ReaderTabContext";

export { ReaderTabBridge } from "@/features/chat/components/ChatWorkspace";

/** Hands a test the reader tab controller its provider gives out. */
export function ReaderTabControllerProbe({
  onReady,
}: {
  onReady: (controller: ReaderTabController) => void
}) {
  const controller = useReaderTabOpener()
  useEffect(() => {
    if (controller) onReady(controller)
  }, [controller, onReady])
  return null
}

export function clickAndKeepDefault(link: HTMLElement): boolean {
  let prevented = true
  const stopNavigation = (event: Event) => {
    prevented = (event as MouseEvent).defaultPrevented
    event.preventDefault()
  }
  window.addEventListener('click', stopNavigation)
  try {
    fireEvent.click(link)
  } finally {
    window.removeEventListener('click', stopNavigation)
  }
  return !prevented
}
