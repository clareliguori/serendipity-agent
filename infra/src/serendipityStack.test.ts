import { App } from "aws-cdk-lib";
import { Match, Template } from "aws-cdk-lib/assertions";
import { parseConfig } from "./config";
import { SerendipityStack } from "./serendipityStack";

const rawConfig = {
  account: "111122223333",
  region: "us-west-2",
  vaultBucket: "amzn-s3-demo-bucket",
  parametersPrefix: "vault/Serendipity/",
  emailAddress: "jane@example.com",
  timezone: "America/Los_Angeles",
  reports: [
    {
      name: "Alpha",
      parametersFile: "Alpha interests.md",
      schedule: { dayOfWeek: "THU", time: "06:00", everyWeeks: 2, startDate: "2026-12-10" },
    },
    {
      name: "Beta",
      parametersFile: "Beta interests.md",
      schedule: { dayOfWeek: "MON", time: "18:30", startDate: "2026-12-07" },
    },
  ],
};

function synth(): Template {
  const config = parseConfig(rawConfig);
  const app = new App();
  const stack = new SerendipityStack(app, "Test", {
    env: { account: config.account, region: config.region },
    config,
  });
  return Template.fromStack(stack);
}

describe("SerendipityStack", () => {
  const template = synth();

  test("creates one weekly schedule per report in the configured timezone", () => {
    template.resourceCountIs("AWS::Scheduler::Schedule", 2);
    template.hasResourceProperties("AWS::Scheduler::Schedule", {
      ScheduleExpression: "cron(0 6 ? * THU *)",
      ScheduleExpressionTimezone: "America/Los_Angeles",
    });
    template.hasResourceProperties("AWS::Scheduler::Schedule", {
      ScheduleExpression: "cron(30 18 ? * MON *)",
    });
  });

  test("passes the report settings to the container", () => {
    template.hasResourceProperties("AWS::ECS::TaskDefinition", {
      Family: "serendipity-Alpha",
      ContainerDefinitions: [
        Match.objectLike({
          Environment: Match.arrayWith([
            { Name: "PARAMETERS_S3_URI", Value: "s3://amzn-s3-demo-bucket/vault/Serendipity/Alpha interests.md" },
          ]),
          Secrets: [Match.objectLike({ Name: "BRAVE_API_KEY" })],
        }),
      ],
    });
    for (const env of [
      { Name: "SCHEDULE_EVERY_WEEKS", Value: "2" },
      { Name: "SCHEDULE_START_DATE", Value: "2026-12-10" },
    ]) {
      template.hasResourceProperties("AWS::ECS::TaskDefinition", {
        Family: "serendipity-Alpha",
        ContainerDefinitions: [Match.objectLike({ Environment: Match.arrayWith([env]) })],
      });
    }
  });

  test("limits each task role to its own parameters file", () => {
    template.hasResourceProperties("AWS::IAM::Policy", {
      PolicyDocument: {
        Statement: Match.arrayWith([
          {
            Action: "s3:GetObject",
            Effect: "Allow",
            Resource: {
              "Fn::Join": ["", ["arn:", { Ref: "AWS::Partition" }, ":s3:::amzn-s3-demo-bucket/vault/Serendipity/Beta interests.md"]],
            },
          },
        ]),
      },
    });
  });

  test("verifies the email address's domain with Easy DKIM", () => {
    template.hasResourceProperties("AWS::SES::EmailIdentity", { EmailIdentity: "example.com" });
    template.hasOutput("DkimRecord1", {});
  });

  test("allows no inbound traffic to the tasks", () => {
    template.hasResourceProperties("AWS::EC2::SecurityGroup", {
      SecurityGroupIngress: Match.absent(),
    });
  });
});

describe("parseConfig", () => {
  test("rejects a start date that is not on the schedule's day of week", () => {
    const bad = structuredClone(rawConfig);
    bad.reports[0].schedule.startDate = "2026-12-11";
    expect(() => parseConfig(bad)).toThrow("is not a THU");
  });

  test("rejects duplicate report names", () => {
    const bad = structuredClone(rawConfig);
    bad.reports[1].name = "Alpha";
    expect(() => parseConfig(bad)).toThrow("duplicated");
  });

  test("defaults everyWeeks to 1", () => {
    expect(parseConfig(rawConfig).reports[1].schedule.everyWeeks).toBe(1);
  });
});
