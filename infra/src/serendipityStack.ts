import * as path from "path";
import { CfnOutput, Duration, Stack, StackProps, TimeZone } from "aws-cdk-lib";
import * as ec2 from "aws-cdk-lib/aws-ec2";
import { Platform } from "aws-cdk-lib/aws-ecr-assets";
import * as ecs from "aws-cdk-lib/aws-ecs";
import * as iam from "aws-cdk-lib/aws-iam";
import * as logs from "aws-cdk-lib/aws-logs";
import * as scheduler from "aws-cdk-lib/aws-scheduler";
import * as targets from "aws-cdk-lib/aws-scheduler-targets";
import * as secretsmanager from "aws-cdk-lib/aws-secretsmanager";
import * as ses from "aws-cdk-lib/aws-ses";
import { Construct } from "constructs";
import { SerendipityConfig } from "./config";

// Must match the model used in src/orchestrator_agent.py and src/sub_agent_tools.py
const MODEL_ID = "anthropic.claude-haiku-4-5-20251001-v1:0";
const INFERENCE_PROFILE_ID = `global.${MODEL_ID}`;

export interface SerendipityStackProps extends StackProps {
  readonly config: SerendipityConfig;
}

export class SerendipityStack extends Stack {
  constructor(scope: Construct, id: string, props: SerendipityStackProps) {
    super(scope, id, props);
    const { config } = props;

    // Default VPC public subnets with a public IP and no inbound rules: the tasks only make
    // outbound calls, and this avoids paying for a NAT gateway.
    const vpc = ec2.Vpc.fromLookup(this, "DefaultVpc", { isDefault: true });
    const cluster = new ecs.Cluster(this, "Cluster", { vpc });
    const securityGroup = new ec2.SecurityGroup(this, "TaskSecurityGroup", {
      vpc,
      description: "Serendipity agent tasks: outbound only, no inbound",
      allowAllOutbound: true,
    });
    const subnets: ec2.SubnetSelection = { subnetType: ec2.SubnetType.PUBLIC };

    const image = ecs.ContainerImage.fromAsset(path.join(__dirname, "..", ".."), {
      platform: Platform.LINUX_AMD64,
    });

    // Created empty; put the real value in with `aws secretsmanager put-secret-value` (see README)
    const braveApiKey = new secretsmanager.Secret(this, "BraveApiKey", {
      description: "Brave Search API key for the serendipity agent",
    });

    const emailIdentity = new ses.EmailIdentity(this, "EmailIdentity", {
      identity: ses.Identity.email(config.emailAddress),
    });
    // Verifying the address's domain with Easy DKIM makes SES sign as the domain, so mail
    // providers can confirm the domain sent it. Publish the DkimRecord outputs in its DNS.
    const emailDomain = config.emailAddress.split("@")[1];
    const domainIdentity = new ses.EmailIdentity(this, "DomainIdentity", {
      identity: ses.Identity.domain(emailDomain),
    });

    const logGroup = new logs.LogGroup(this, "Logs", {
      retention: logs.RetentionDays.ONE_MONTH,
    });

    for (const report of config.reports) {
      const taskDefinition = new ecs.FargateTaskDefinition(this, `${report.name}Task`, {
        family: `serendipity-${report.name}`,
        cpu: 1024,
        memoryLimitMiB: 4096,
        runtimePlatform: {
          cpuArchitecture: ecs.CpuArchitecture.X86_64,
          operatingSystemFamily: ecs.OperatingSystemFamily.LINUX,
        },
      });

      taskDefinition.addContainer("agent", {
        image,
        logging: ecs.LogDrivers.awsLogs({ logGroup, streamPrefix: report.name }),
        environment: {
          REPORT_NAME: report.name,
          PARAMETERS_S3_URI: `s3://${config.vaultBucket}/${config.parametersPrefix}${report.parametersFile}`,
          EMAIL_TO: config.emailAddress,
          EMAIL_FROM: config.emailAddress,
          SCHEDULE_START_DATE: report.schedule.startDate,
          SCHEDULE_EVERY_WEEKS: String(report.schedule.everyWeeks),
          SCHEDULE_TIMEZONE: config.timezone,
          MAX_RUN_MINUTES: "90",
        },
        secrets: {
          BRAVE_API_KEY: ecs.Secret.fromSecretsManager(braveApiKey),
        },
      });

      // Each report's task role can read only its own parameters file
      const taskRole = taskDefinition.taskRole;
      taskRole.addToPrincipalPolicy(
        new iam.PolicyStatement({
          actions: ["s3:GetObject"],
          resources: [
            `arn:${this.partition}:s3:::${config.vaultBucket}/${config.parametersPrefix}${report.parametersFile}`,
          ],
        }),
      );
      taskRole.addToPrincipalPolicy(
        new iam.PolicyStatement({
          actions: ["bedrock:InvokeModel", "bedrock:InvokeModelWithResponseStream"],
          resources: [
            `arn:${this.partition}:bedrock:${this.region}:${this.account}:inference-profile/${INFERENCE_PROFILE_ID}`,
            // Global inference profiles route to the model in any region
            `arn:${this.partition}:bedrock:*::foundation-model/${MODEL_ID}`,
            `arn:${this.partition}:bedrock:::foundation-model/${MODEL_ID}`,
          ],
        }),
      );
      emailIdentity.grantSendEmail(taskRole);
      domainIdentity.grantSendEmail(taskRole);

      const [hour, minute] = report.schedule.time.split(":");
      new scheduler.Schedule(this, `${report.name}Schedule`, {
        description:
          `Serendipity ${report.name} report: ${report.schedule.dayOfWeek} ${report.schedule.time} ` +
          `${config.timezone}, every ${report.schedule.everyWeeks} week(s) from ${report.schedule.startDate}`,
        // Fires weekly; the container skips weeks that don't match everyWeeks
        schedule: scheduler.ScheduleExpression.cron({
          minute: String(Number(minute)),
          hour: String(Number(hour)),
          weekDay: report.schedule.dayOfWeek,
          timeZone: TimeZone.of(config.timezone),
        }),
        target: new targets.EcsRunFargateTask(cluster, {
          taskDefinition,
          assignPublicIp: true,
          vpcSubnets: subnets,
          securityGroups: [securityGroup],
          retryAttempts: 2,
          maxEventAge: Duration.hours(1),
        }),
      });
    }

    new CfnOutput(this, "ClusterName", { value: cluster.clusterName });
    new CfnOutput(this, "SecurityGroupId", { value: securityGroup.securityGroupId });
    new CfnOutput(this, "SubnetIds", {
      value: vpc.selectSubnets(subnets).subnetIds.join(","),
    });
    new CfnOutput(this, "BraveApiKeySecretArn", { value: braveApiKey.secretArn });
    new CfnOutput(this, "LogGroupName", { value: logGroup.logGroupName });
    domainIdentity.dkimRecords.forEach((record, i) => {
      new CfnOutput(this, `DkimRecord${i + 1}`, {
        description: `CNAME record to add to the DNS for ${emailDomain}`,
        value: `${record.name} CNAME ${record.value}`,
      });
    });
  }
}
