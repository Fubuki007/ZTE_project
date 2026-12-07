function design = optimize_ris_joint(z,p,phase_code)
% 原方案 max min Jq：SCA更新W，逐阵元枚举离散相位。

% ---- 1. 根据粗位置初始化RIS离散相位和多用户信道 ----
U=p.K_stream; Nt=p.Ntx*p.Nty; Q=size(z,1);
use_pdhg = isfield(p,'ris_pdhg') || (isfield(p,'full_fixed') && isfield(p,'fixed_bits'));
bits = 0;
if isfield(p,'full_fixed') && isfield(p,'fixed_bits'), bits = p.fixed_bits; end
mul = @(a,b) fixed_matmul(a,b,bits);
quantize = @(x) fixed_quantize(x,bits);
gamma=10.^(p.comm_sinr_db/10); noise=p.comm_noise;
g=channel_geometry(z,p);
gd=g.transmit/sqrt(Nt);
gr=g.to_ris/sqrt(Nt);
levels=exp(1j*2*pi*(0:2^p.ris_bits-1)/2^p.ris_bits);
V=g.V;
actual_V=V;
if bits > 0
    V=quantize(V);
    if p.ris_bits==2, levels=[1 1j -1 -1j]; end
end
weights=exp(1j*phase_code*(0:Q-1)); % 两组配置使用不同的目标相位权重。
angle0=angle(sum(conj(V)./max(abs(V),eps).*weights,2));
phase=exp(1j*2*pi/2^p.ris_bits*round(angle0*2^p.ris_bits/(2*pi)));
if bits>0 && p.ris_bits==2
    phase=complex(round(real(phase)),round(imag(phase)));
end
c=mul(phase.',V); % 将各RIS阵元的反射响应叠加到目标方向。
users=[p.user_R(:),zeros(U,1),p.user_theta(:),p.user_phi(:)];
user=channel_geometry(users,p);
carrier=exp(-1j*2*pi*p.fc/p.c*(norm(p.ris_pos)+user.rr-p.user_R(:).'));
user.V=user.V.*carrier;
actual_user_V=user.V;
if bits>0, user.V=quantize(user.V); end
H=user.transmit+mul(user.to_ris,conj(mul(phase.',user.V))); % 合并用户的直达与RIS反射通信信道。

% ---- 2. 用ZF预编码初始化发射波束，再交替优化波束和RIS相位 ----
if bits == 0
    W=H/(H'*H);
else
    % 在定点 QR 上构造 ZF。秩不足时从匹配波束起步。
    [basis,R,order] = fixed_qr(quantize(H),bits,2^(2-bits)*max(vecnorm(H)));
    W=H;
    if size(R,1)==U
        W=zeros(Nt,U);
        W(:,order)=mul(basis,fixed_tri_solve(R,eye(U),bits)');
    end
end
W=normalize_beam(W,bits);
if ~use_pdhg
    options=optimoptions('coneprog','Display','none','ConstraintTolerance',1e-7, ...
        'OptimalityTolerance',1e-7,'LinearSolver','normal','MaxIterations',200);
end
n=Nt*U;
for outer=1:p.outer_iterations
    if use_pdhg
        margin = 1e-4;
        if bits > 0, margin = max(margin,2^(3-bits)); end
        [C,h,groups,Aeq]=conic_blocks(H,gamma*(1+margin),noise);
    else
        [cones,Aeq]=communication_cones(H,gamma*(1+1e-4),noise);
    end

    % 固定RIS相位，将最弱目标照射能量的优化转化为逐次凸近似问题。
    for iteration=1:p.sca_iterations
        for k=1:U
            W(:,k)=W(:,k)*exp(-1j*angle(mul(H(:,k)',W(:,k))));
        end
        A=zeros(Q,2*n+1); b=zeros(Q,1);
        for q=1:Q
            Sq=quantize(mul(gd(:,q),gd(:,q)')+abs(c(q))^2*mul(gr,gr'));
            gradient=mul(Sq,W); % 在当前发射波束处线性化目标照射能量。
            A(q,:)=[-2*real(gradient(:)).',-2*imag(gradient(:)).',1];
            if bits == 0
                b(q)=-real(sum(conj(W(:)).*gradient(:)));
            else
                b(q)=-real(mul(W(:)',gradient(:)));
            end
        end
        f=zeros(2*n+1,1); f(end)=-1; % 最小化负的公共能量下界，即提高最弱目标的照射能量。
        if use_pdhg
            x0=[real(W(:));imag(W(:));min(energy(W,gd,gr,c,bits))];
            x=fixed_conic_step(A,b,C,h,groups,Aeq,x0,bits);
        else
            [x,~,flag]=coneprog(f,cones,A,b,Aeq,zeros(U,1),[],[],options);
            if isempty(x) || ~ismember(flag,[1 -7])
                continue;
            end
        end
        candidate=reshape(x(1:n)+1j*x(n+(1:n)),Nt,U);
        if use_pdhg
            % PDHG 有有限迭代残差，从上一个波束朝候选方向搜索可行步长。
            direction=candidate-W;
            for backtrack=0:10
                candidate=quantize(W+2^-backtrack*direction);
                if norm(candidate,'fro')>1, candidate=normalize_beam(candidate,bits); end
                if feasible(candidate,H,noise,gamma,bits), break; end
            end
        end
        if ~feasible(candidate,H,noise,gamma,bits), continue; end
        old=min(energy(W,gd,gr,c,bits)); new=min(energy(candidate,gd,gr,c,bits));
        if new>=old
            W=candidate; 
        end
    end

    % 固定发射波束，逐阵元枚举量化相位，保留满足通信SINR且提升目标能量的相位。
    direct_power=sum(abs(mul(gd',W)).^2,2).';
    reflected_power=sum(abs(mul(gr',W)).^2);
    for index=1:numel(phase)
        selected=phase(index); best=min(direct_power+abs(c).^2*reflected_power);
        for value=levels
            if value==phase(index), continue; end
            delta=value-phase(index); trial=c+delta*V(index,:);
            score=min(direct_power+abs(trial).^2*reflected_power);
            if score>best
                Hnext=H+mul(user.to_ris,conj(delta*user.V(index,:)));
                if all(sinr_value(mul(Hnext',W),noise)>=gamma)
                    selected=value; best=score;
                end
            end
        end
        delta=selected-phase(index);
        c=c+delta*V(index,:); H=H+mul(user.to_ris,conj(delta*user.V(index,:)));
        phase(index)=selected;
    end
end
% 用未量化的信道复核实际发射设计，避免把量化后的可行性当成真实可行性。
actual_H=H;
actual_c=c;
if bits > 0
    actual_H=user.transmit+user.to_ris*conj(phase.'*actual_user_V);
    actual_c=phase.'*actual_V;
end
design=struct('W',W,'phase',phase,'sinr',sinr_value(actual_H'*W,noise), ...
    'min_energy',min(energy(W,gd,gr,actual_c,0)),'power',norm(W,'fro')^2);
end


function value=energy(W,gd,gr,c,bits)
% 计算每个目标的直达与RIS辅助照射能量之和。
value=sum(abs(fixed_matmul(gd',W,bits)).^2,2).' ...
    +abs(c).^2*sum(abs(fixed_matmul(gr',W,bits)).^2);
end

function W=normalize_beam(W,bits)
if bits == 0
    W=W/max(norm(W,'fro'),eps);
else
    W=fixed_quantize(W/max(norm(W,'fro'),eps)*(1-2^(2-bits)),bits);
end
end

function yes=feasible(W,H,noise,gamma,bits)
yes=norm(W,'fro')<=1+1e-6 && all(sinr_value(fixed_matmul(H',W,bits),noise)>=gamma);
end


function value=sinr_value(Y,noise)
% 对角项是用户期望信号，其余列是其他用户的数据流干扰。
desired=abs(diag(Y)).^2;
value=desired./(sum(abs(Y).^2,2)-desired+noise);
end

function [cones,equality]=communication_cones(H,gamma,noise)
% 将总功率约束和用户SINR约束写成二阶锥，发射波束用实部、虚部表示。
[C,h,groups,equality] = conic_blocks(H,gamma,noise);
for u=1:numel(groups)
    rows=groups{u};
    A=C(rows(2:end),:);
    if u==1, A=sparse(A); end
    cones(u)=secondordercone(A,-h(rows(2:end)),C(rows(1),:).',-h(rows(1))); %#ok<AGROW>
end
end

function [C,h,groups,equality]=conic_blocks(H,gamma,noise)
[Nt,U]=size(H); n=Nt*U; nv=2*n+1;
C=[zeros(1,nv);eye(2*n),zeros(2*n,1)];
h=[1;zeros(2*n,1)];
groups={1:size(C,1)};
equality=zeros(U,nv);
for u=1:U
    realpart=zeros(U,nv); imagpart=zeros(U,nv);
    for j=1:U
        ix=(j-1)*Nt+(1:Nt);
        realpart(j,ix)=real(H(:,u)).'; realpart(j,n+ix)=imag(H(:,u)).';
        imagpart(j,ix)=-imag(H(:,u)).'; imagpart(j,n+ix)=real(H(:,u)).';
    end
    other=[1:u-1,u+1:U];
    A=[realpart(other,:);imagpart(other,:);zeros(1,nv)];
    b=zeros(size(A,1),1); b(end)=-sqrt(noise(u));
    d=realpart(u,:).'/sqrt(gamma(u));
    groups{u+1}=size(C,1)+(1:size(A,1)+1); %#ok<AGROW>
    C=[C;d.';A]; %#ok<AGROW>
    h=[h;0;-b]; %#ok<AGROW>
    equality(u,:)=imagpart(u,:); % 令期望信号虚部为零，便于表示SINR锥约束。
end
end

