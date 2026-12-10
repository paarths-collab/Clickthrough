"use client";

import { useEffect } from "react";

export default function WallController() {
  useEffect(() => {
    let mounted = true;
    let dispose;

    import("../app.js")
      .then(({ mountWall }) => {
        if (mounted) dispose = mountWall();
      })
      .catch((error) => {
        if (mounted) console.error("Could not initialize the interactive wall.", error);
      });

    return () => {
      mounted = false;
      dispose?.();
    };
  }, []);

  return null;
}
