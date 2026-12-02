# RDS swap alarm verification (Vega-Sport #364)

The December 2 inbox sample shows at least eight ALARM messages for the Ohio RDS instance, four of them in 17 minutes. Receipt times do not identify the individual CloudWatch transitions. [Incident #364](https://github.com/VegaInteligence/Vega-Sport/issues/364)

## Failure modes and inputs

The test cases below were specified before the template change. Each synthetic input starts with four normal five-minute averages. A high is 300 MiB, a normal is 200 MiB, and 256 MiB is the exact threshold.

| Input following the initial normal periods | Previous rule (3 of 3) | Proposed rule (3 of 4) |
| --- | --- | --- |
| Six highs, one normal, six highs | ALARM, OK, ALARM | ALARM |
| Three highs then one normal, repeated four times | Four ALARM and four OK | One ALARM |
| Two highs alone, or a single 1,264 MiB spike | No transition | No transition |
| Three consecutive highs | ALARM on the third high | ALARM on the third high |
| Six highs, six normals, six highs, two normals | ALARM, OK, ALARM, OK | ALARM, OK, ALARM, OK |
| High, normal, high, high | No transition | ALARM on the third high |
| Six periods at exactly 256 MiB | No transition | No transition |

After sustained high swap, the new rule tolerates one normal period and recovers after the second. Three nonconsecutive highs in a window can also open an incident. The test uses complete five-minute averages to exercise the configured voting rule. CloudWatch evaluates every minute and can receive delayed or missing readings. [AWS alarm evaluation](https://docs.aws.amazon.com/AmazonCloudWatch/latest/monitoring/alarm-evaluation.html)

## Reproduction and results

Run from the repository root with the backend Python dependencies, Node 24, and cfn-lint 1.43.0.

```sh
npm ci --prefix backend/api
CI=true PYTHONPATH=backend:backend/tests python -m unittest -v \
  test_alerts test_deploy_grants test_vague3_infra_optimisations test_panna_infra
cfn-lint --regions us-east-2 -- infra/aws/*.yaml
cfn-lint --regions us-east-1 -- infra/aws/alerts-edge.yaml
```

With the previous template at `ff8d886c53`, the targeted run reported eight failing assertions. The brief dip produced ALARM, OK, ALARM and the four repeating dips produced eight transitions. With the new template, all 70 tests above passed, including the alert log-filter cases. CloudFormation lint passed in both regions.

Production acceptance requires comparing the state-change timestamps in CloudWatch or the original emails, then observing a sustained incident and its recovery after deployment.
