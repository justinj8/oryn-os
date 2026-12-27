import { useEffect } from "react";

let page = "";
let waiting = 0;
const write = () => {
  document.title = `${waiting ? `(${waiting}) ` : ""}${page ? `${page} · ` : ""}Oryn OS`;
};

/** This page's name in the browser tab. */
export function usePageTitle(title: string) {
  useEffect(() => {
    page = title;
    write();
  }, [title]);
}

/** How many requests wait on this person, in front of whatever page is open, so another tab still shows it. */
export function useWaitingTitle(count: number) {
  useEffect(() => {
    waiting = count;
    write();
    return () => {
      waiting = 0;
      write();
    };
  }, [count]);
}
