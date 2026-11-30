[CmdletBinding()]
param(
    [Parameter(Position=0)][ValidateSet('upload','pilot','run','status','fetch')][string]$Action='status',
    [Parameter(Mandatory)][ValidatePattern('^[a-f0-9]{40}$')][string]$Release,
    [ValidateSet('pilot','full')][string]$Profile='full',
    [ValidateRange(1,16)][int]$Workers=10
)
$ErrorActionPreference='Stop'
$project=Split-Path $PSScriptRoot -Parent
$relative='stage3-RIS与毫米波通感一体化联合优化算法方案/code'
$target='jzm123@100.120.122.2'
$remote="/home/jzm123/AAA_ZTEproject/RIS_UAV_agentic/releases/$Release"
$agentic="$remote/code/uav/agentic_ran"
$sshOptions=@('-i',(Join-Path $env:USERPROFILE '.ssh/codex_zte_automation_ed25519'),
    '-o','BatchMode=yes','-o','IdentitiesOnly=yes','-o','StrictHostKeyChecking=yes','-o','ConnectTimeout=10')

function Remote([string]$command) {
    & ssh @sshOptions $target $command
    if($LASTEXITCODE -ne 0){throw "Remote command failed: $LASTEXITCODE"}
}

switch($Action) {
    upload {
        $head=(git -C $project rev-parse HEAD).Trim()
        if($head -ne $Release){throw "Upload must use the current committed release ($head != $Release)"}
        $staging=Join-Path $project 'tmp/uav-agentic'
        New-Item -ItemType Directory -Force -Path $staging | Out-Null
        $bundle=Join-Path $staging "$Release.tar"
        $base=@('build_default_params.m','channel_geometry.m','joint_estimator_fast.m',
            'prepare_ris_observation.m','refine_ris_parameters.m','evaluate_estimation.m','coarse_array_angles.m')
        $paths=@("$relative/uav/nlos_crb","$relative/uav/agentic_ran")+@($base | ForEach-Object {"$relative/$_"})
        & git -C $project archive --format=tar "--output=$bundle" HEAD -- @paths
        if($LASTEXITCODE -ne 0){throw 'Source archive failed'}
        Remote "test ! -e $remote && mkdir -p $remote/code"
        & scp @sshOptions $bundle "${target}:$remote/source.tar"
        if($LASTEXITCODE -ne 0){throw 'Source upload failed'}
        Remote "tar -xf $remote/source.tar --strip-components=2 -C $remote/code && sed -i 's/\r$//' $agentic/run_server.sh && chmod +x $agentic/run_server.sh && bash -n $agentic/run_server.sh"
        $verify=@"
import hashlib,pathlib,tarfile,json
root=pathlib.Path('$remote')
checked=[]
with tarfile.open(root/'source.tar') as archive:
    for member in archive.getmembers():
        if not member.isfile(): continue
        rel=pathlib.PurePosixPath(member.name).parts[2:]
        if rel[-1] == 'run_server.sh':
            expected=hashlib.sha256(archive.extractfile(member).read().replace(b'\r\n', b'\n')).hexdigest()
        else:
            expected=hashlib.sha256(archive.extractfile(member).read()).hexdigest()
        p=root/'code'/pathlib.Path(*rel)
        actual=hashlib.sha256(p.read_bytes()).hexdigest()
        assert actual==expected,str(p)
        checked.append({'file':'/'.join(rel),'sha256':actual})
(root/'deployment_hashes.json').write_text(json.dumps(checked,indent=2))
print('Verified immutable archive:',len(checked),'files, release=$Release')
"@
        $verify | & ssh @sshOptions $target 'python3 -'
        if($LASTEXITCODE -ne 0){throw 'Deployment hash verification failed'}
    }
    pilot {
        $launch=@"
import os,pathlib,subprocess
root=pathlib.Path('$agentic')
env=os.environ.copy()
env['AGENTIC_PROFILE']='pilot'
env['AGENTIC_WORKERS']='$Workers'
env['AGENTIC_OUT_DIR']=str(root/'results_pilot')
with (root/'supervisor_pilot.log').open('a') as log:
    p=subprocess.Popen(['bash','run_server.sh'],cwd=root,env=env,stdin=subprocess.DEVNULL,
        stdout=log,stderr=log,start_new_session=True)
print('Pilot Supervisor PID',p.pid)
"@
        $launch | & ssh @sshOptions $target 'python3 -'
        if($LASTEXITCODE -ne 0){throw 'Pilot launch failed'}
    }
    run {
        $launch=@"
import json,os,pathlib,subprocess
root=pathlib.Path('$agentic')
pilot_verif=json.loads((root/'results_pilot/verification.json').read_text())
pilot_aud=json.loads((root/'results_pilot/independent_audit.json').read_text())
assert pilot_verif['passed'] and pilot_aud['passed'], 'Gate 3 pilot must pass before Gate 4 full run!'
env=os.environ.copy()
env['AGENTIC_PROFILE']='full'
env['AGENTIC_WORKERS']='$Workers'
env['AGENTIC_OUT_DIR']=str(root/'results_full')
with (root/'supervisor_full.log').open('a') as log:
    p=subprocess.Popen(['bash','run_server.sh'],cwd=root,env=env,stdin=subprocess.DEVNULL,
        stdout=log,stderr=log,start_new_session=True)
print('Full Supervisor PID',p.pid)
"@
        $launch | & ssh @sshOptions $target 'python3 -'
        if($LASTEXITCODE -ne 0){throw 'Full run launch failed'}
    }
    status {
        $status=@"
import json,pathlib
root=pathlib.Path('$agentic/results_$Profile')
state=(root/'state').read_text().strip() if (root/'state').exists() else 'NOT_STARTED'
workers=[]
for p in sorted(root.glob('worker_*.json')):
    workers.append(json.loads(p.read_text()))
saved_iso=len(list((root/'samples_iso').glob('iso_*.json'))) if (root/'samples_iso').exists() else 0
saved_a=len(list((root/'samples_a').glob('*.json'))) if (root/'samples_a').exists() else 0
saved_b=len(list((root/'samples_b').glob('*.json'))) if (root/'samples_b').exists() else 0
manifest=root/'manifest.json'
m=json.loads(manifest.read_text()) if manifest.exists() else {}
print(json.dumps({
    'profile':'$Profile',
    'state':state,
    'iso':f"{saved_iso}/{m.get('total_isolated_scenes','?')}",
    'track_a':f"{saved_a}/{m.get('total_track_a_cases','?')}",
    'track_b':f"{saved_b}/{m.get('total_track_b_tasks','?')}",
    'has_audit':(root/'independent_audit.json').exists(),
    'workers_active':len(workers),
    'workers_sample':workers[:4]
},indent=2))
"@
        $status | & ssh @sshOptions $target 'python3 -'
        if($LASTEXITCODE -ne 0){throw 'Status failed'}
    }
    fetch {
        Remote "test -f $agentic/results_$Profile/independent_audit.json && grep -qx COMPLETE $agentic/results_$Profile/state"
        $dest=Join-Path $project "server-results/uav-agentic_ran/$Release/$Profile"
        New-Item -ItemType Directory -Force -Path $dest | Out-Null
        $files=@('manifest.json','noise_calibration.json','isolated_b0_b1.json','summary.json','verification.json','independent_audit.json','track_a_metrics.csv','track_b_metrics.csv')
        foreach($file in $files) {
            & scp @sshOptions "${target}:$agentic/results_$Profile/$file" $dest
            if($LASTEXITCODE -ne 0){throw "Fetch failed: $file"}
        }
        & scp @sshOptions "${target}:$remote/deployment_hashes.json" $dest
        if($LASTEXITCODE -ne 0){throw 'Deployment hashes fetch failed'}
    }
}
