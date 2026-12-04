#!/usr/bin/env bash
# The cold-start arms' weights and images, made once and kept (PLAN.md 2.8): the weight bucket's
# copy of the pinned revision, an EBS snapshot holding the same files (the snapshot arm), and a
# machine image with that volume and the server, weights-fetch and device-plugin images
# already in containerd (the baked arm).
#
# A plain instance does it, never a cluster node: it boots the same EKS AL2023 NVIDIA image
# Karpenter gives the GPU nodes, copies the weights from the hub (checked against the hub's
# SHA-256) into the bucket and onto a second volume, pulls the images, and powers off. The
# volume is snapshotted, the instance imaged, and the instance terminated. Everything is
# tagged project=ballast; the snapshot and the image are kept resources (`teardown check`
# lists them), older ones are deleted here.
#
# Skips whatever already exists for the same inputs. Writes snapshot_id and ami_id to
# $GITHUB_OUTPUT when set, and prints them.
#
#   CLUSTER REGION WEIGHTS_BUCKET BAKE_PROFILE REPO REVISION VLLM_IMAGE CPU_IMAGE PLUGIN_IMAGE
set -euo pipefail

: "${CLUSTER:?}" "${REGION:?}" "${WEIGHTS_BUCKET:?}" "${BAKE_PROFILE:?}" "${REPO:?}" \
  "${REVISION:?}" "${VLLM_IMAGE:?}" "${CPU_IMAGE:?}" "${PLUGIN_IMAGE:?}"
export AWS_DEFAULT_REGION="$REGION"
PREFIX="$REPO/$REVISION"

k8s=$(aws eks describe-cluster --name "$CLUSTER" --query cluster.version --output text)
base=$(aws ssm get-parameter --query Parameter.Value --output text \
  --name "/aws/service/eks/optimized-ami/$k8s/amazon-linux-2023/x86_64/nvidia/recommended/image_id")
# The CPU image is left out of the key: it is rebuilt on every commit, and a bake is 40 minutes.
# The baked node has an earlier build of it; the weights init container pulls the current tag
# over the layers already there, and that pull is timed in the weights interval.
key=$(printf '%s\n' "$base" "$REVISION" "$VLLM_IMAGE" "$PLUGIN_IMAGE" | sha256sum | cut -c1-16)
echo "base image $base (Kubernetes $k8s); bake key $key"

find_snapshot() {
  aws ec2 describe-snapshots --owner-ids self --query 'Snapshots[0].SnapshotId' --output text \
    --filters "Name=tag:project,Values=ballast" "Name=tag:ballast.dev/arm,Values=snapshot" \
              "Name=tag:ballast.dev/revision,Values=$REVISION" "Name=status,Values=completed"
}
find_image() {
  aws ec2 describe-images --owners self --query 'Images[0].ImageId' --output text \
    --filters "Name=tag:project,Values=ballast" "Name=tag:ballast.dev/arm,Values=baked" \
              "Name=tag:ballast.dev/bake-key,Values=$key" "Name=state,Values=available"
}
snapshot=$(find_snapshot)
image=$(find_image)

if [ "$snapshot" = None ] || [ "$image" = None ]; then
  # The hub's file list and checksums at the pinned revision; the manifest the arms check.
  tree=$(curl -fsSL "https://huggingface.co/api/models/$REPO/tree/$REVISION")
  manifest=$(python3 -c '
import json, sys
t = json.loads(sys.argv[1])
files = {f["path"]: f["size"] for f in t if f["type"] == "file"}
sha = {f["path"]: f["lfs"]["oid"] for f in t if f["type"] == "file" and f.get("lfs")}
print(json.dumps({"repo": sys.argv[2], "revision": sys.argv[3], "files": files, "sha256": sha}))
' "$tree" "$REPO" "$REVISION")
  files=$(python3 -c 'import json,sys; print(" ".join(json.loads(sys.argv[1])["files"]))' "$manifest")
  checks=$(python3 -c 'import json,sys; print("\n".join(f"{v}  {k}" for k, v in json.loads(sys.argv[1])["sha256"].items()))' "$manifest")

  subnet=$(aws ec2 describe-subnets --query 'Subnets[0].SubnetId' --output text \
    --filters "Name=tag:karpenter.sh/discovery,Values=$CLUSTER")
  sg=$(aws ec2 describe-security-groups --query 'SecurityGroups[0].GroupId' --output text \
    --filters "Name=tag:karpenter.sh/discovery,Values=$CLUSTER")

  userdata=$(mktemp)
  cat > "$userdata" <<EOF
#!/bin/bash
set -euo pipefail
exec > /var/log/ballast-bake.log 2>&1
done_() {
  rc=\$?
  what=failed; [ "\$rc" = 0 ] && what=ok
  aws s3 cp /var/log/ballast-bake.log "s3://$WEIGHTS_BUCKET/bake/$key/\$what.log" || true
  shutdown -h now
}
trap done_ EXIT
command -v aws >/dev/null || dnf install -y awscli-2
export AWS_DEFAULT_REGION=$REGION
for i in \$(seq 1 120); do [ -e /dev/xvdb ] && break; sleep 1; done
mkfs.xfs -f /dev/xvdb
mkdir -p /opt/ballast/weights
mount /dev/xvdb /opt/ballast/weights
cd /opt/ballast/weights
if aws s3 ls "s3://$WEIGHTS_BUCKET/$PREFIX/manifest.json"; then
  aws s3 sync "s3://$WEIGHTS_BUCKET/$PREFIX/" .
else
  for f in $files; do
    curl -fsSL --retry 5 -o "\$f" "https://huggingface.co/$REPO/resolve/$REVISION/\$f"
  done
  sha256sum -c <<'SUMS'
$checks
SUMS
  echo '$manifest' > manifest.json
  for f in $files; do aws s3 cp "\$f" "s3://$WEIGHTS_BUCKET/$PREFIX/\$f"; done
  aws s3 cp manifest.json "s3://$WEIGHTS_BUCKET/$PREFIX/manifest.json"
fi
python3 - <<'PY'
import json, os
m = json.load(open("manifest.json"))
for name, size in m["files"].items():
    assert os.path.getsize(name) == size, name
print("weights checked:", len(m["files"]), "files")
PY
cd /
sync
umount /opt/ballast/weights
systemctl start containerd
pw=\$(aws ecr get-login-password)
ctr -n k8s.io images pull --user "AWS:\$pw" "$VLLM_IMAGE"
ctr -n k8s.io images pull --user "AWS:\$pw" "$CPU_IMAGE"
ctr -n k8s.io images pull "$PLUGIN_IMAGE"
ctr -n k8s.io images ls -q
sync
EOF

  # A log left by an earlier bake of the same inputs must not pass for this one's.
  aws s3 rm --recursive --quiet "s3://$WEIGHTS_BUCKET/bake/$key/" || true
  instance=$(aws ec2 run-instances --image-id "$base" --instance-type m6i.large \
    --iam-instance-profile "Name=$BAKE_PROFILE" \
    --network-interfaces "DeviceIndex=0,SubnetId=$subnet,Groups=$sg,AssociatePublicIpAddress=true" \
    --instance-initiated-shutdown-behavior stop \
    --metadata-options HttpTokens=required,HttpEndpoint=enabled \
    --block-device-mappings \
      'DeviceName=/dev/xvda,Ebs={VolumeSize=100,VolumeType=gp3,DeleteOnTermination=true}' \
      'DeviceName=/dev/xvdb,Ebs={VolumeSize=20,VolumeType=gp3,DeleteOnTermination=true}' \
    --user-data "file://$userdata" \
    --tag-specifications \
      "ResourceType=instance,Tags=[{Key=project,Value=ballast},{Key=Name,Value=ballast-bake}]" \
      "ResourceType=volume,Tags=[{Key=project,Value=ballast}]" \
    --query 'Instances[0].InstanceId' --output text)
  echo "bake instance $instance"
  # It must not outlive this script, whatever happens below.
  trap 'aws ec2 terminate-instances --instance-ids "$instance" >/dev/null || true' EXIT
  # EC2 is eventually consistent: a new instance's ID can be unknown for a few seconds.
  aws ec2 wait instance-exists --instance-ids "$instance"

  state=""
  for _ in $(seq 1 240); do
    state=$(aws ec2 describe-instances --instance-ids "$instance" \
      --query 'Reservations[0].Instances[0].State.Name' --output text)
    [ "$state" = stopped ] && break
    sleep 15
  done
  if ! aws s3 ls "s3://$WEIGHTS_BUCKET/bake/$key/ok.log" >/dev/null; then
    echo "the bake did not finish (instance $state); its log:" >&2
    aws s3 cp "s3://$WEIGHTS_BUCKET/bake/$key/failed.log" - 2>/dev/null | tail -60 >&2 \
      || aws ec2 get-console-output --instance-id "$instance" --latest --output text | tail -60 >&2
    exit 1
  fi
  aws s3 cp "s3://$WEIGHTS_BUCKET/bake/$key/ok.log" - | tail -8

  tags="{Key=project,Value=ballast},{Key=ballast.dev/revision,Value=$REVISION}"
  if [ "$snapshot" = None ]; then
    # shellcheck disable=SC2016 # the backticks are a JMESPath literal, not a substitution
    volume=$(aws ec2 describe-instances --instance-ids "$instance" --output text \
      --query 'Reservations[0].Instances[0].BlockDeviceMappings[?DeviceName==`/dev/xvdb`].Ebs.VolumeId')
    snapshot=$(aws ec2 create-snapshot --volume-id "$volume" --description "ballast weights $PREFIX" \
      --tag-specifications "ResourceType=snapshot,Tags=[$tags,{Key=ballast.dev/arm,Value=snapshot}]" \
      --query SnapshotId --output text)
  fi
  if [ "$image" = None ]; then
    image=$(aws ec2 create-image --instance-id "$instance" --name "ballast-baked-$key-$(date +%s)" \
      --description "EKS AL2023 NVIDIA $base with $PREFIX and the server images" \
      --tag-specifications \
        "ResourceType=image,Tags=[$tags,{Key=ballast.dev/arm,Value=baked},{Key=ballast.dev/bake-key,Value=$key}]" \
        "ResourceType=snapshot,Tags=[$tags,{Key=ballast.dev/arm,Value=baked},{Key=ballast.dev/bake-key,Value=$key}]" \
      --query ImageId --output text)
  fi
  for _ in $(seq 1 240); do
    s=$(aws ec2 describe-snapshots --snapshot-ids "$snapshot" --query 'Snapshots[0].State' --output text)
    i=$(aws ec2 describe-images --image-ids "$image" --query 'Images[0].State' --output text)
    [ "$s" = completed ] && [ "$i" = available ] && break
    [ "$s" = error ] || [ "$i" = failed ] && { echo "snapshot $s, image $i" >&2; exit 1; }
    sleep 15
  done
  aws ec2 terminate-instances --instance-ids "$instance" >/dev/null
  trap - EXIT
fi

# Older bakes are storage nobody will use again.
for old in $(aws ec2 describe-images --owners self --output text --query 'Images[].ImageId' \
    --filters "Name=tag:project,Values=ballast" "Name=tag:ballast.dev/arm,Values=baked"); do
  [ "$old" = "$image" ] && continue
  snaps=$(aws ec2 describe-images --image-ids "$old" --output text \
    --query 'Images[0].BlockDeviceMappings[].Ebs.SnapshotId')
  aws ec2 deregister-image --image-id "$old"
  for s in $snaps; do aws ec2 delete-snapshot --snapshot-id "$s"; done
  echo "deleted older baked image $old"
done
for old in $(aws ec2 describe-snapshots --owner-ids self --output text --query 'Snapshots[].SnapshotId' \
    --filters "Name=tag:project,Values=ballast" "Name=tag:ballast.dev/arm,Values=snapshot"); do
  [ "$old" = "$snapshot" ] && continue
  aws ec2 delete-snapshot --snapshot-id "$old"
  echo "deleted older weight snapshot $old"
done

echo "snapshot_id=$snapshot ami_id=$image"
if [ -n "${GITHUB_OUTPUT:-}" ]; then
  echo "snapshot_id=$snapshot" >> "$GITHUB_OUTPUT"
  echo "ami_id=$image" >> "$GITHUB_OUTPUT"
fi
