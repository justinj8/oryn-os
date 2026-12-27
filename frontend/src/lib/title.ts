import { useEffect } from "react";

let page = "";
let waiting = "";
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

/** How many requests wait on this person ("" for none), in front of whatever page is open, so another tab still shows it. */
export function useWaitingTitle(count: string) {
  useEffect(() => {
    waiting = count;
    write();
    return () => {
      waiting = "";
      write();
    };
  }, [count]);
}
