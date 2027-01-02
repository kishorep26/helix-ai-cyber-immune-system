import Head from "next/head";
import type { MouseEvent, ReactNode } from "react";

import { Mark } from "@/components/Mark";
import { PORTFOLIO, REPOSITORY, SITE_URL } from "@/lib/site";

interface Props {
  title: string;
  description: string;
  /** The path of the page. Left out for error pages, which have no address of their own. */
  path?: string;
  home?: boolean;
  /** The part of the address after `#` is the key to a watch. Nothing on the page may change it. */
  keepFragment?: boolean;
  children: ReactNode;
}

function skip(event: MouseEvent) {
  event.preventDefault();
  document.getElementById("main")?.focus();
}

export function Page({ title, description, path, home, keepFragment, children }: Props) {
  const image = `${SITE_URL}/share.png`;
  return (
    <>
      <Head>
        <title>{title}</title>
        <meta name="description" content={description} />
        {path ? (
          <link rel="canonical" href={SITE_URL + path} />
        ) : (
          <meta name="robots" content="noindex" />
        )}
        {path && <meta property="og:url" content={SITE_URL + path} />}
        <meta property="og:type" content="website" />
        <meta property="og:site_name" content="Helix" />
        <meta property="og:title" content={title} />
        <meta property="og:description" content={description} />
        <meta property="og:image" content={image} />
        <meta property="og:image:width" content="1200" />
        <meta property="og:image:height" content="630" />
        <meta property="og:image:alt" content="Helix: is your site broken, and why?" />
        <meta name="twitter:card" content="summary_large_image" />
        <meta name="twitter:title" content={title} />
        <meta name="twitter:description" content={description} />
        <meta name="twitter:image" content={image} />
      </Head>
      <a className="skip" href="#main" onClick={keepFragment ? skip : undefined}>
        Skip to the content
      </a>
      <header className="top">
        <div className="wrap">
          {/* Plain links on purpose: every page is a small static file. */}
          <a className="brand" href="/">
            <Mark />
            Helix
          </a>
          <nav aria-label="Main">
            <a href="/about-checks">About the checks</a>
            <a href={REPOSITORY}>Source code</a>
            <a href={PORTFOLIO}>Portfolio</a>
          </nav>
        </div>
      </header>
      <main
        id="main"
        className={home ? "wrap home" : "wrap inner"}
        tabIndex={keepFragment ? -1 : undefined}
      >
        {children}
      </main>
      <footer className="foot">
        <div className="wrap">
          <p>
            Made by <a href={PORTFOLIO}>Kishore Prashanth</a>. Free, with no ads and no accounts.
          </p>
          <a href="/about-checks#stored">Privacy</a>
          <a href="/about-checks#opt-out">Stop Helix visiting your site</a>
          <a href={REPOSITORY}>Source code</a>
          <a href={`${REPOSITORY}/blob/main/LICENSE`}>MIT licence</a>
        </div>
      </footer>
    </>
  );
}
