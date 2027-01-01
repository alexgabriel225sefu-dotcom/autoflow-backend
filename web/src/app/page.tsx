import type { Metadata } from "next";
import { pageMetadata } from "@/lib/page-metadata";
import { WaitlistForm } from "@/components/blocks/waitlist-form";
import { JsonLd } from "@/components/marketing/json-ld";
import { Hero, Opening } from "@/components/landing/hero";
import {
  BrokerHub, Decisions, FilmSection, Sentence, StopAnyTime, Technology,
} from "@/components/landing/sections";
import {
  BlogTeaser, ForBrokers, LandingFooter, LastCall, Plans, Questions,
} from "@/components/landing/closing-sections";
import { ScrollMotion } from "@/components/landing/scroll-motion";
import { ORGANIZATION_LD, SOFTWARE_LD, WEBSITE_LD } from "@/lib/json-ld";
import "./landing-hero.css";
import "./landing-sections.css";

export const metadata: Metadata = pageMetadata({
  path: "/",
  title: "Apex4Traders: trading rules for cTrader and MetaTrader 5",
  description:
    "Write a trading rule in plain words, read it back and test it on a cTrader or MetaTrader 5 demo account before you automate it.",
});

export default function Landing() {
  return (
    <main className="mkt ld">
      <JsonLd data={ORGANIZATION_LD} />
      <JsonLd data={WEBSITE_LD} />
      <JsonLd data={SOFTWARE_LD} />
      <Opening />
      <Hero />
      <BrokerHub />
      <Sentence />
      <FilmSection />
      <Technology />
      <Decisions />
      <StopAnyTime />
      <ForBrokers />
      <BlogTeaser />
      <Plans waitlist={<WaitlistForm source="landing" />} />
      <Questions realOrders="Only on demo accounts in this release. Live trading is not available yet." />
      <LastCall />
      <LandingFooter onLanding />
      <ScrollMotion />
    </main>
  );
}
