#!/usr/bin/env node
import * as path from "path";
import { App } from "aws-cdk-lib";
import { loadConfig } from "./config";
import { SerendipityStack } from "./serendipityStack";

const app = new App();
// config.json holds account-specific details and is not version controlled
const config = loadConfig(path.join(__dirname, "..", "config.json"));

new SerendipityStack(app, "SerendipityAgent", {
  env: { account: config.account, region: config.region },
  config,
});
