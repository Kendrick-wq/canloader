package com.mycompany.UDPClient;

/**
 *
 * @author sunwoda
 */

public class TcpDevInfo {
    private final String serverIp;
    private final int port;

    public TcpDevInfo(String serverIp, int port) {
        this.serverIp = serverIp;
        this.port = port;
    }

    public String getServerIp() { 
        return serverIp; 
    }
    
    public int getPort() { 
        return port; 
    }
    
    @Override
    public String toString() {
        return "TcpDevInfo{IP='" + serverIp + "', Port=" + port + "}";
    }
    
    @Override
    public boolean equals(Object o) {
        if (this == o) return true;
        if (o == null || getClass() != o.getClass()) return false;
        TcpDevInfo that = (TcpDevInfo) o;
        return port == that.port && serverIp.equals(that.serverIp);
    }

    @Override
    public int hashCode() {
        return 31 * serverIp.hashCode() + port;
    }
    
}

