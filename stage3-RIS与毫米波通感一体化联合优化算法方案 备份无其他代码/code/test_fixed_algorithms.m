function test_fixed_algorithms()
% 验证全尺寸混合基 FFT、定点 QR 和小规模锥求解。
rng(20261207,'twister');
for n = [256 3168 12672]
    x = randn(n,4)+1j*randn(n,4);
    expected = fft(x);
    relative24 = norm(fixed_fft(x,n,1,24)-expected,'fro')/norm(expected,'fro');
    relative32 = norm(fixed_fft(x,n,1,32)-expected,'fro')/norm(expected,'fro');
    relative8 = norm(fixed_fft(x,n,1,8)-expected,'fro')/norm(expected,'fro');
    assert(relative24<1e-5 && relative8>relative24 && relative8<.2);
    assert(relative32<1e-7 && relative32<relative24);
end
A = randn(60,5)+1j*randn(60,5);
[Q,R,order] = fixed_qr(A,24,1e-6);
assert(norm(Q*R-A(:,order),'fro')/norm(A,'fro')<1e-5);
% maximize t, subject to |w|<=1 and t<=w.
for bits = [0 32 24 16 12 8]
    result = fixed_conic_step([-1 1],0,[0 0;1 0],[1;0],{1:2},zeros(0,2),[.5;.5],bits);
    assert(norm(result-[1;1],inf)<.05);
end
% Large products cancel to an integer that binary64 multiplication alone loses.
u=2^30+99;
a=[u,u-1];
b=[u;-u-1];
assert(fixed_matmul(a,b,32)==1 && fixed_matmul(-a,b,32)==-1);
assert(fixed_matmul(complex(a,a),complex(b,b),32)==2i);
assert(fixed_matmul(repmat(a,1,12288),repmat(b,12288,1),32)==12288);
end
