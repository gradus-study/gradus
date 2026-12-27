// Modified by the Gradus project, 2026.
// Citation clicks record whether panel handling permits the browser's default navigation.
import { fireEvent } from "@testing-library/react";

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
